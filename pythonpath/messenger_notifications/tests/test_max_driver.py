"""Unit tests for the Max driver. Stdlib only (unittest + mock)."""

import unittest
from unittest import mock

from messenger_notifications.base import (
    FilePayload,
    MessengerAuthError,
    MessengerParamError,
    MessengerSendError,
    get_driver,
)
from messenger_notifications.tests.test_pachca_driver import Resp, make_content

UPLOADS_RESPONSE = {"url": "https://iu.oneme.ru/upload", "token": "UPLOADTOK"}
UPLOAD_FILE_RESPONSE = {"photos": {"photoIds": {"token": "FILETOK"}}}


def make_driver(**config):
    cfg = {"driver": "max", "access_token": "MAXTOKEN"}
    cfg.update(config)
    return get_driver("max")(cfg)


def message_bodies(post):
    return [
        c[1]["json"]
        for c in post.call_args_list
        if c[0][0].endswith("/messages")
    ]


class TestMaxDriver(unittest.TestCase):
    def test_raw_token_header_and_query_param(self):
        driver = make_driver()
        with mock.patch("requests.post", return_value=Resp(200)) as post:
            driver.send("123", make_content())
        call = post.call_args_list[0]
        self.assertEqual(call[1]["headers"], {"Authorization": "MAXTOKEN"})
        self.assertEqual(call[1]["params"], {"chat_id": 123})

    def test_text_only_message_with_link_button(self):
        driver = make_driver()
        with mock.patch("requests.post", return_value=Resp(200)) as post:
            driver.send(
                "123", make_content(description="d", text="t", url="http://u")
            )
        self.assertEqual(len(post.call_args_list), 1)
        body = post.call_args_list[0][1]["json"]
        self.assertEqual(body["format"], "markdown")
        # no [..](..) syntax in text — Max ignores it; URL goes to a button
        self.assertEqual(body["text"], "**report**\nd\nt")
        self.assertEqual(
            body["attachments"],
            [
                {
                    "type": "inline_keyboard",
                    "payload": {
                        "buttons": [[
                            {"type": "link", "text": "Открыть в Superset",
                             "url": "http://u"}
                        ]]
                    },
                }
            ],
        )

    def test_no_button_without_url(self):
        driver = make_driver()
        with mock.patch("requests.post", return_value=Resp(200)) as post:
            driver.send("123", make_content(description="d", text="t"))
        body = post.call_args_list[0][1]["json"]
        self.assertNotIn("attachments", body)
        self.assertEqual(body["text"], "**report**\nd\nt")

    def test_image_flow_and_nested_token(self):
        # token arrives nested in the upload POST response for images
        driver = make_driver()
        responses = [
            Resp(200, json_data={"url": "https://iu.oneme.ru/upload"}),
            Resp(200, json_data=dict(UPLOAD_FILE_RESPONSE)),
            Resp(200),
        ]
        with mock.patch("requests.post", side_effect=responses) as post:
            driver.send(
                "123",
                make_content(files=[FilePayload("s.png", b"png", "image")]),
            )
        upload, upload_url, message = post.call_args_list
        self.assertEqual(upload[1]["params"], {"type": "image"})
        self.assertEqual(upload_url[0][0], "https://iu.oneme.ru/upload")
        self.assertEqual(list(upload_url[1]["files"]), ["data"])
        body = message[1]["json"]
        self.assertEqual(
            body["attachments"],
            [{"type": "image", "payload": {"token": "FILETOK"}}],
        )

    def test_token_from_uploads_response_used_directly(self):
        # for files the token may come with the /uploads response; a
        # file-only report sends the text message first, then the file
        driver = make_driver()
        responses = [
            Resp(200, json_data=dict(UPLOADS_RESPONSE)),
            Resp(200, json_data={}),
            Resp(200),  # text message
            Resp(200),  # file message
        ]
        with mock.patch("requests.post", side_effect=responses) as post:
            driver.send(
                "123",
                make_content(
                    description="d", files=[FilePayload("r.csv", b"a,b", "file")]
                ),
            )
        bodies = message_bodies(post)
        self.assertEqual(len(bodies), 2)
        self.assertEqual(bodies[0]["text"], "**report**\nd")
        self.assertNotIn("attachments", bodies[0])
        self.assertEqual(
            bodies[1]["attachments"],
            [{"type": "file", "payload": {"token": "UPLOADTOK"}}],
        )

    def test_files_never_mix_with_images(self):
        driver = make_driver()
        responses = [
            # image upload pair
            Resp(200, json_data={"url": "u1"}),
            Resp(200, json_data={"token": "IMG"}),
            # file upload pair
            Resp(200, json_data={"url": "u2"}),
            Resp(200, json_data={"token": "DOC"}),
            # message with images, then message with the single file
            Resp(200),
            Resp(200),
        ]
        with mock.patch(
            "requests.post", side_effect=responses
        ) as post, mock.patch("time.sleep"):
            driver.send(
                "123",
                make_content(
                    files=[
                        FilePayload("s.png", b"1", "image"),
                        FilePayload("r.csv", b"c", "file"),
                    ]
                ),
            )
        bodies = message_bodies(post)
        self.assertEqual(len(bodies), 2)
        self.assertEqual(
            bodies[0]["attachments"],
            [{"type": "image", "payload": {"token": "IMG"}}],
        )
        self.assertEqual(
            bodies[1]["attachments"],
            [{"type": "file", "payload": {"token": "DOC"}}],
        )
        self.assertIn("**report**", bodies[1]["text"])

    def _upload_responses(self, n):
        # upload + upload-url responses per file, then message responses
        responses = []
        for i in range(n):
            responses.append(Resp(200, json_data={"url": f"u{i}"}))
            responses.append(Resp(200, json_data={"token": f"T{i}"}))
        return responses

    def test_keyboard_on_first_image_batch_only(self):
        driver = make_driver()
        # 13 images -> 2 batches (12 + 1): button only on the first
        images = [FilePayload(f"s{i}.png", b"x", "image") for i in range(13)]
        responses = self._upload_responses(13) + [Resp(200), Resp(200)]
        with mock.patch(
            "requests.post", side_effect=responses
        ) as post, mock.patch("time.sleep"):
            driver.send("123", make_content(files=images, url="http://u"))
        bodies = message_bodies(post)
        self.assertEqual(len(bodies), 2)
        types_first = [a["type"] for a in bodies[0]["attachments"]]
        self.assertEqual(types_first.count("inline_keyboard"), 1)
        self.assertEqual(len(types_first), 13)  # 12 images + keyboard
        types_second = [a["type"] for a in bodies[1]["attachments"]]
        self.assertEqual(types_second, ["image"])  # no keyboard on tail

    def test_files_only_keyboard_on_text_message(self):
        driver = make_driver()
        responses = self._upload_responses(1) + [Resp(200), Resp(200)]
        with mock.patch(
            "requests.post", side_effect=responses
        ) as post, mock.patch("time.sleep"):
            driver.send(
                "123",
                make_content(
                    url="http://u",
                    files=[FilePayload("r.csv", b"a,b", "file")],
                ),
            )
        bodies = message_bodies(post)
        self.assertEqual(len(bodies), 2)
        # text message carries the keyboard; the file message does not
        self.assertEqual(
            [a["type"] for a in bodies[0]["attachments"]],
            ["inline_keyboard"],
        )
        self.assertEqual(
            [a["type"] for a in bodies[1]["attachments"]], ["file"]
        )

    def test_attachment_not_ready_retried_then_succeeds(self):
        driver = make_driver()
        not_ready = Resp(400, json_data={"code": "attachment.not.ready"})
        with mock.patch(
            "requests.post", side_effect=[not_ready, Resp(200)]
        ), mock.patch("time.sleep") as sleep:
            driver.send("123", make_content())  # should not raise
        sleep.assert_called_once()

    def test_attachment_not_ready_exhausts_retries(self):
        driver = make_driver()
        not_ready = Resp(400, json_data={"code": "attachment.not.ready"})
        with mock.patch(
            "requests.post", return_value=not_ready
        ), mock.patch("time.sleep"), self.assertRaises(MessengerParamError):
            driver.send("123", make_content())

    def test_rate_limit_and_auth_errors(self):
        driver = make_driver()
        with mock.patch(
            "requests.post", return_value=Resp(429)
        ) as post, self.assertRaises(MessengerSendError):
            driver.send("123", make_content())
        self.assertEqual(len(post.call_args_list), 1)
        with mock.patch(
            "requests.post", return_value=Resp(401)
        ), self.assertRaises(MessengerAuthError):
            driver.send("123", make_content())

    def test_dm_fallback_chat_404_retries_as_user_id(self):
        # a user dialog id used as chat_id: first call 404, retry with
        # user_id delivers
        driver = make_driver()
        responses = [
            Resp(200, json_data={"url": "https://iu/upload"}),
            Resp(200, json_data={"token": "T"}),
            Resp(404),  # chat_id: not a chat
            Resp(200),  # user_id dialog: delivered
        ]
        with mock.patch(
            "requests.post", side_effect=responses
        ) as post, mock.patch("time.sleep"):
            driver.send(
                "9001",
                make_content(files=[FilePayload("s.png", b"x", "image")]),
            )
        # messages only (upload calls carry no params): chat 404 + user ok
        messages = [
            c for c in post.call_args_list if c[0][0].endswith("/messages")
        ]
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0][1]["params"], {"chat_id": 9001})
        self.assertEqual(messages[1][1]["params"], {"user_id": 9001})

    def test_dm_fallback_not_triggered_on_success(self):
        driver = make_driver()
        with mock.patch("requests.post", return_value=Resp(200)) as post:
            driver.send("123", make_content())
        for call in post.call_args_list:
            self.assertEqual(call[1]["params"], {"chat_id": 123})

    def test_verify_config_passthrough(self):
        driver = make_driver(verify=False)
        with mock.patch("requests.post", return_value=Resp(200)) as post:
            driver.send("123", make_content())
        self.assertIs(post.call_args_list[0][1]["verify"], False)

    def test_chat_id_validation(self):
        driver_cls = get_driver("max")
        driver_cls.validate_chat_id("123")
        with self.assertRaises(MessengerParamError):
            driver_cls.validate_chat_id("-100")


if __name__ == "__main__":
    unittest.main()
