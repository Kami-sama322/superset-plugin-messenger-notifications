"""Unit tests for the Pachca driver. Stdlib only (unittest + mock)."""

import unittest
from unittest import mock

from messenger_notifications.base import (
    FilePayload,
    MessageContent,
    MessengerAuthError,
    MessengerParamError,
    MessengerSendError,
    get_driver,
)


class Resp:
    def __init__(self, status_code=200, headers=None, json_data=None):
        self.status_code = status_code
        self.headers = headers or {}
        self._json = json_data or {}
        self.text = f"resp-{status_code}"

    def json(self):
        return self._json


UPLOAD_RESPONSE = {
    "key": "attaches/files/93746/abc/${filename}",
    "direct_url": "https://s3.example.com/bucket",
    "policy": "base64policy",
    "x-amz-credential": "AKIA/example",
    "x-amz-algorithm": "AWS4-HMAC-SHA256",
    "x-amz-date": "20260101T000000Z",
    "x-amz-signature": "sig",
}


def make_driver():
    return get_driver("pachca")(
        {"driver": "pachca", "bot_token": "TOKEN", "api_url": "https://api.test/v1"}
    )


def make_content(**kwargs) -> MessageContent:
    return MessageContent(title=kwargs.pop("title", "report"), **kwargs)


def call_url(call):
    return call[0][1]


def call_kwargs(call):
    return call[1]


def message_calls(req):
    return [c for c in req.call_args_list if call_url(c).endswith("/messages")]


class TestPachcaDriver(unittest.TestCase):
    def test_upload_flow_order_and_payload(self):
        driver = make_driver()
        responses = [
            Resp(201, json_data=dict(UPLOAD_RESPONSE)),
            Resp(204),
            Resp(201),
        ]
        with mock.patch("requests.request", side_effect=responses) as req:
            driver.send(
                "334",
                make_content(
                    files=[FilePayload(name="shot.png", content=b"png", kind="image")]
                ),
            )
        self.assertEqual(len(req.call_args_list), 3)
        upload_call, s3_call, msg_call = req.call_args_list

        # 1. POST /uploads with Bearer header
        self.assertEqual(call_url(upload_call), "https://api.test/v1/uploads")
        self.assertEqual(
            call_kwargs(upload_call)["headers"],
            {"Authorization": "Bearer TOKEN"},
        )

        # 2. S3 presigned POST: no direct_url in form, file last,
        #    ${filename} replaced, no Authorization header
        self.assertEqual(call_url(s3_call), UPLOAD_RESPONSE["direct_url"])
        s3_kwargs = call_kwargs(s3_call)
        self.assertIsNone(s3_kwargs["headers"])
        self.assertNotIn("direct_url", s3_kwargs["data"])
        self.assertEqual(s3_kwargs["data"]["key"], "attaches/files/93746/abc/shot.png")
        self.assertEqual(list(s3_kwargs["files"]), ["file"])

        # 3. POST /messages: entity_id int, markdown text, image file entry
        self.assertEqual(call_url(msg_call), "https://api.test/v1/messages")
        message = call_kwargs(msg_call)["json"]["message"]
        self.assertEqual(message["entity_id"], 334)
        self.assertEqual(message["content"], "**report**")
        self.assertEqual(
            message["files"],
            [
                {
                    "key": "attaches/files/93746/abc/shot.png",
                    "name": "shot.png",
                    "size": 3,
                    "file_type": "image",
                }
            ],
        )

    def test_markdown_rendering_escapes_and_links(self):
        driver = make_driver()
        with mock.patch("requests.request", return_value=Resp(201)) as req:
            driver.send(
                "334",
                make_content(
                    title="re[port] *x*",
                    description="desc <b>",
                    text="alert text",
                    url="http://host/dash",
                ),
            )
        message = call_kwargs(message_calls(req)[0])["json"]["message"]
        self.assertEqual(
            message["content"],
            "**[re\\[port\\] \\*x\\*](http://host/dash)**\ndesc <b>\nalert text",
        )

    def test_text_only_message_omits_files(self):
        driver = make_driver()
        with mock.patch("requests.request", return_value=Resp(201)) as req:
            driver.send("334", make_content(text="just text"))
        self.assertEqual(len(message_calls(req)), 1)
        message = call_kwargs(message_calls(req)[0])["json"]["message"]
        self.assertEqual(message["content"], "**report**\njust text")
        self.assertNotIn("files", message)

    def test_non_image_file_entry_has_no_file_type(self):
        # file_type is deliberately omitted for non-images: Pachca
        # auto-detects by extension and "file" would force a plain-file card
        driver = make_driver()
        responses = [
            Resp(201, json_data=dict(UPLOAD_RESPONSE)),
            Resp(204),
            Resp(201),
        ]
        with mock.patch("requests.request", side_effect=responses) as req:
            driver.send(
                "334",
                make_content(
                    files=[FilePayload(name="data.csv", content=b"a,b", kind="file")]
                ),
            )
        entry = call_kwargs(message_calls(req)[0])["json"]["message"]["files"][0]
        self.assertEqual(
            entry,
            {
                "key": "attaches/files/93746/abc/data.csv",
                "name": "data.csv",
                "size": 3,
            },
        )

    def test_auth_error(self):
        driver = make_driver()
        with mock.patch(
            "requests.request", return_value=Resp(401)
        ) as req, self.assertRaises(MessengerAuthError):
            driver.send("334", make_content())
        self.assertEqual(len(req.call_args_list), 1)

    def test_param_and_not_found_errors(self):
        driver = make_driver()
        for status in (400, 404, 422):
            with self.subTest(status=status), mock.patch(
                "requests.request", return_value=Resp(status)
            ), self.assertRaises(MessengerParamError):
                driver.send("334", make_content())

    def test_rate_limit_no_retry_when_retry_after_large(self):
        driver = make_driver()
        resp = Resp(429, headers={"Retry-After": "120"})
        with mock.patch(
            "requests.request", return_value=resp
        ) as req, mock.patch("time.sleep") as sleep, self.assertRaises(
            MessengerSendError
        ):
            driver.send("334", make_content())
        self.assertEqual(len(req.call_args_list), 1)
        sleep.assert_not_called()

    def test_rate_limit_no_retry_on_malformed_retry_after(self):
        driver = make_driver()
        resp = Resp(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"})
        with mock.patch(
            "requests.request", return_value=resp
        ) as req, mock.patch("time.sleep") as sleep, self.assertRaises(
            MessengerSendError
        ):
            driver.send("334", make_content())
        self.assertEqual(len(req.call_args_list), 1)
        sleep.assert_not_called()

    def test_rate_limit_single_retry_when_retry_after_small(self):
        driver = make_driver()
        responses = [Resp(429, headers={"Retry-After": "5"}), Resp(201)]
        with mock.patch(
            "requests.request", side_effect=responses
        ), mock.patch("time.sleep") as sleep:
            driver.send("334", make_content())
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(sleep.call_args[0][0], 5)

    def test_batching_twelve_files_into_two_messages(self):
        driver = make_driver()
        files = [
            FilePayload(name=f"shot-{i}.png", content=b"x", kind="image")
            for i in range(12)
        ]
        # upload+S3 interleave per file: build the sequence pairwise
        responses = []
        for _ in range(12):
            responses.append(Resp(201, json_data=dict(UPLOAD_RESPONSE)))
            responses.append(Resp(204))
        responses += [Resp(201), Resp(201)]
        with mock.patch("requests.request", side_effect=responses) as req:
            driver.send("334", make_content(files=files))
        calls = message_calls(req)
        self.assertEqual(len(calls), 2)
        first = call_kwargs(calls[0])["json"]["message"]["files"]
        second = call_kwargs(calls[1])["json"]["message"]["files"]
        self.assertEqual(len(first), 10)
        self.assertEqual(len(second), 2)

    def test_chat_id_validation(self):
        driver_cls = get_driver("pachca")
        driver_cls.validate_chat_id("334")  # ok
        with self.assertRaises(MessengerParamError):
            driver_cls.validate_chat_id("-100123")  # negative: Telegram, not Pachca
        with self.assertRaises(MessengerParamError):
            driver_cls.validate_chat_id("12a")

    def test_unknown_driver_raises_value_error(self):
        with self.assertRaises(ValueError):
            get_driver("nonexistent")


if __name__ == "__main__":
    unittest.main()
