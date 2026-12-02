"""Unit tests for the Telegram driver. Stdlib only (unittest + mock)."""

import unittest
from unittest import mock

import requests

from messenger_notifications.base import (
    FilePayload,
    MessengerAuthError,
    MessengerParamError,
    MessengerSendError,
    get_driver,
)
from messenger_notifications.drivers.telegram import TEXT_LIMIT
from messenger_notifications.tests.test_pachca_driver import Resp, make_content


def make_driver():
    return get_driver("telegram")({"driver": "telegram", "bot_token": "TGTOKEN"})


def calls_to(req, method):
    return [c for c in req.call_args_list if call_url(c).endswith(method)]


def call_url(call):
    return call[0][1]


def call_kwargs(call):
    return call[1]


class TestTelegramDriver(unittest.TestCase):
    def test_base_url_carries_token(self):
        driver = make_driver()
        with mock.patch("requests.request", return_value=Resp(200)) as req:
            driver.send("-100123", make_content())
        self.assertTrue(call_url(req.call_args_list[0]).startswith(
            "https://api.telegram.org/botTGTOKEN/"
        ))

    def test_text_only_html_message(self):
        driver = make_driver()
        with mock.patch("requests.request", return_value=Resp(200)) as req:
            driver.send(
                "-100123",
                make_content(title="a<b>", description="d", text="t", url="http://u"),
            )
        self.assertEqual(len(req.call_args_list), 1)
        kwargs = call_kwargs(req.call_args_list[0])
        body = kwargs["json"]
        self.assertEqual(body["chat_id"], -100123)
        self.assertEqual(body["parse_mode"], "HTML")
        self.assertTrue(body["disable_web_page_preview"])
        self.assertEqual(
            body["text"],
            "<b><a href=\"http://u\">a&lt;b&gt;</a></b>\nd\nt",
        )

    def test_single_image_sends_photo(self):
        driver = make_driver()
        with mock.patch("requests.request", return_value=Resp(200)) as req:
            driver.send(
                "42",
                make_content(files=[FilePayload("s.png", b"png", "image")]),
            )
        self.assertEqual(len(calls_to(req, "/sendMessage")), 1)
        photo = calls_to(req, "/sendPhoto")
        self.assertEqual(len(photo), 1)
        self.assertEqual(call_kwargs(photo[0])["data"], {"chat_id": 42})
        self.assertEqual(list(call_kwargs(photo[0])["files"]), ["photo"])

    def test_eleven_images_send_group_plus_photo(self):
        # sendMediaGroup takes 2-10 items; a 1-item tail must go as photo
        driver = make_driver()
        files = [FilePayload(f"s{i}.png", b"x", "image") for i in range(11)]
        with mock.patch("requests.request", return_value=Resp(200)) as req:
            driver.send("42", make_content(files=files))
        groups = calls_to(req, "/sendMediaGroup")
        photos = calls_to(req, "/sendPhoto")
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(photos), 1)

    def test_oversized_photo_sent_as_document(self):
        driver = make_driver()
        big = FilePayload("big.png", b"x" * (10 * 1024 * 1024 + 1), "image")
        with mock.patch("requests.request", return_value=Resp(200)) as req:
            driver.send("42", make_content(files=[big]))
        self.assertEqual(len(calls_to(req, "/sendPhoto")), 0)
        docs = calls_to(req, "/sendDocument")
        self.assertEqual(len(docs), 1)
        # caption is plain text — no entities shown to users
        self.assertEqual(call_kwargs(docs[0])["data"]["caption"], "report")

    def test_render_html_never_exceeds_limit_or_split_entities(self):
        driver = make_driver()
        content = make_content(
            title="t" * 100, description="d" * 3000, text="x" * 3000
        )
        rendered = driver._render_html(content)
        self.assertLessEqual(len(rendered), 4096)
        # no entity split: no '&' immediately cut at the boundary
        self.assertNotIn("&&", rendered)

    def test_render_html_short_text_with_huge_description_terminates(self):
        # regression: max(1, ...) never let a 1-char text shrink to empty,
        # so the huge description branch was never reached -> infinite loop
        driver = make_driver()
        content = make_content(text="x", description="d" * 5000)
        rendered = driver._render_html(content)
        self.assertLessEqual(len(rendered), TEXT_LIMIT)

    def test_exception_text_has_no_token(self):
        # urllib3 embeds the URL path (with the token) in exception text;
        # the driver must sanitize it — it lands in error_message + emails
        driver = make_driver()
        with mock.patch(
            "requests.request",
            side_effect=requests.exceptions.ConnectionError(
                "Max retries exceeded with url: /botTGTOKEN/sendMessage"
            ),
        ), self.assertRaises(MessengerSendError) as ctx:
            driver.send("42", make_content())
        self.assertNotIn("TGTOKEN", str(ctx.exception))
        self.assertIn("***", str(ctx.exception))
        # no cause chain: celery prints the full chain into its logs
        self.assertIsNone(ctx.exception.__cause__)
    def test_two_images_send_media_group_with_attach_refs(self):
        driver = make_driver()
        with mock.patch("requests.request", return_value=Resp(200)) as req:
            driver.send(
                "42",
                make_content(
                    files=[
                        FilePayload("a.png", b"1", "image"),
                        FilePayload("b.png", b"2", "image"),
                    ]
                ),
            )
        group = calls_to(req, "/sendMediaGroup")
        self.assertEqual(len(group), 1)
        kwargs = call_kwargs(group[0])
        self.assertEqual(kwargs["data"]["chat_id"], 42)
        self.assertEqual(
            kwargs["data"]["media"],
            '[{"type": "photo", "media": "attach://file0"}, '
            '{"type": "photo", "media": "attach://file1"}]',
        )
        self.assertEqual(sorted(kwargs["files"]), ["file0", "file1"])

    def test_twelve_images_split_into_groups_of_ten(self):
        driver = make_driver()
        files = [FilePayload(f"s{i}.png", b"x", "image") for i in range(12)]
        with mock.patch("requests.request", return_value=Resp(200)) as req:
            driver.send("42", make_content(files=files))
        groups = calls_to(req, "/sendMediaGroup")
        self.assertEqual(len(groups), 2)

    def test_documents_sent_separately(self):
        driver = make_driver()
        files = [
            FilePayload("a.png", b"1", "image"),
            FilePayload("r.pdf", b"p", "file"),
            FilePayload("r.csv", b"c", "file"),
        ]
        with mock.patch("requests.request", return_value=Resp(200)) as req:
            driver.send("42", make_content(files=files))
        docs = calls_to(req, "/sendDocument")
        self.assertEqual(len(docs), 2)
        self.assertEqual(call_kwargs(docs[0])["data"]["caption"], "report")

    def test_rate_limit_retry_from_body(self):
        driver = make_driver()
        body = {
            "ok": False,
            "error_code": 429,
            "description": "Too Many Requests: retry after 5",
            "parameters": {"retry_after": 5},
        }
        responses = [Resp(429, json_data=body), Resp(200, json_data={"ok": True})]
        with mock.patch(
            "requests.request", side_effect=responses
        ), mock.patch("time.sleep") as sleep:
            driver.send("42", make_content())
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(sleep.call_args[0][0], 5)

    def test_rate_limit_no_retry_when_large(self):
        driver = make_driver()
        body = {"ok": False, "parameters": {"retry_after": 120}}
        with mock.patch(
            "requests.request", return_value=Resp(429, json_data=body)
        ) as req, mock.patch("time.sleep") as sleep, self.assertRaises(
            MessengerSendError
        ):
            driver.send("42", make_content())
        self.assertEqual(len(req.call_args_list), 1)
        sleep.assert_not_called()

    def test_auth_and_param_errors(self):
        driver = make_driver()
        with mock.patch(
            "requests.request", return_value=Resp(401)
        ), self.assertRaises(MessengerAuthError):
            driver.send("42", make_content())
        with mock.patch(
            "requests.request", return_value=Resp(400)
        ), self.assertRaises(MessengerParamError):
            driver.send("42", make_content())

    def test_chat_id_validation_accepts_negative(self):
        driver_cls = get_driver("telegram")
        driver_cls.validate_chat_id("42")
        driver_cls.validate_chat_id("-1001234567890")
        with self.assertRaises(MessengerParamError):
            driver_cls.validate_chat_id("abc")


if __name__ == "__main__":
    unittest.main()
