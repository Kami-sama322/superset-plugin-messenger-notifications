"""Telegram driver: https://api.telegram.org/bot<token>/ (official Bot API).

Facts (https://core.telegram.org/bots/api):
- sendMessage: HTML parse_mode, text <= 4096 chars.
- sendPhoto: multipart field "photo", bot upload limit 10 MB.
- sendMediaGroup: 2-10 items, files referenced as attach://<name>.
- sendDocument: multipart field "document" (CSV must be uploaded, not by URL;
  photos over 10 MB are routed here too).
- 429: retry_after in the JSON body (parameters.retry_after), header fallback.
- Chat IDs: positive for users, negative for groups/supergroups/channels.
- The token lives in the URL path, so requests exception texts embed it:
  every raised message is sanitized (token replaced, no cause chain).
"""

import html
import json
import logging
import re
import time

import requests

from messenger_notifications.base import (
    BaseDriver,
    FilePayload,
    MessageContent,
    MessengerAuthError,
    MessengerParamError,
    MessengerSendError,
    chunks,
)

logger = logging.getLogger(__name__)

DEFAULT_API_URL = "https://api.telegram.org"
TEXT_LIMIT = 4096  # sendMessage cap
CAPTION_LIMIT = 1024
MEDIA_GROUP_SIZE = 10  # sendMediaGroup: 2-10 items
PHOTO_MAX_BYTES = 10 * 1024 * 1024  # sendPhoto bot upload limit
MAX_RATE_LIMIT_RETRY_AFTER = 60  # cap inline sleeps; documented in README


class TelegramDriver(BaseDriver):
    # groups/supergroups/channels have negative ids
    chat_id_pattern = re.compile(r"^-?\d+$")

    def __init__(self, config: dict) -> None:
        super().__init__(config)
        self.bot_token = config["bot_token"]
        api_url = (config.get("api_url") or DEFAULT_API_URL).rstrip("/")
        self.api_url = f"{api_url}/bot{self.bot_token}"
        self.timeout = config.get("timeout", 30)

    def _sanitize(self, value: str) -> str:
        """Strip the bot token from anything that may reach error logs."""
        return value.replace(self.bot_token, "***")

    @staticmethod
    def _parse_retry_after(resp: requests.Response) -> int:
        try:
            body = resp.json()
        except requests.RequestException:
            body = {}
        raw = (
            body.get("parameters", {}).get("retry_after")
            or resp.headers.get("Retry-After")
            or MAX_RATE_LIMIT_RETRY_AFTER
        )
        try:
            return max(0, int(raw))
        except (TypeError, ValueError):
            return MAX_RATE_LIMIT_RETRY_AFTER + 1

    def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: dict | None = None,
        data: dict | None = None,
        files: dict | None = None,
        retry_429: bool = True,
    ) -> requests.Response:
        try:
            resp = requests.request(
                method,
                url,
                json=json_body,
                data=data,
                files=files,
                timeout=self.timeout,
            )
        except requests.RequestException as ex:
            # the token is in the URL path, which requests embeds in the
            # exception text — sanitize and drop the cause chain (celery
            # prints the full "The above exception was the direct cause"
            # traceback into its logs)
            raise MessengerSendError(self._sanitize(str(ex))) from None
        if resp.status_code in (401, 403):
            raise MessengerAuthError(f"{resp.status_code}: {resp.text[:500]}")
        # 400 covers "chat not found"; the Bot API does not use 404
        if resp.status_code in (400, 404, 422):
            raise MessengerParamError(f"{resp.status_code}: {resp.text[:500]}")
        if resp.status_code == 429:
            retry_after = self._parse_retry_after(resp)
            if retry_429 and retry_after <= MAX_RATE_LIMIT_RETRY_AFTER:
                time.sleep(retry_after)
                return self._request(
                    method,
                    url,
                    json_body=json_body,
                    data=data,
                    files=files,
                    retry_429=False,
                )
            raise MessengerSendError(f"429 rate limit: {resp.text[:500]}")
        if resp.status_code >= 400:
            raise MessengerSendError(f"{resp.status_code}: {resp.text[:500]}")
        return resp

    @staticmethod
    def _shrink(value: str) -> str:
        # strictly decreasing: the 80% step stalls on short strings, so
        # fall back to cutting one char — guarantees loop termination
        new_len = int(len(value) * 0.8)
        if new_len >= len(value):
            new_len = len(value) - 1
        return value[:new_len]

    def _render_html(self, content: MessageContent) -> str:
        # Truncate the RAW fields (not the rendered HTML) so entities and
        # tags can never be split; shrink text first, then description.
        text = content.text or ""
        description = content.description or ""
        while True:
            # the title doubles as the link when one exists
            if content.url:
                head = (
                    f'<b><a href="{html.escape(content.url)}">'
                    f"{html.escape(content.title)}</a></b>"
                )
            else:
                head = f"<b>{html.escape(content.title)}</b>"
            parts = [head]
            if description:
                parts.append(html.escape(description))
            if text:
                parts.append(html.escape(text))
            rendered = "\n".join(parts)
            if len(rendered) <= TEXT_LIMIT:
                return rendered
            if text:
                text = self._shrink(text)
            elif description:
                description = self._shrink(description)
            else:
                # only a huge title is left — hard cut is the last resort
                return rendered[:TEXT_LIMIT]

    def _send_message(self, chat_id: str, content: MessageContent) -> None:
        self._request(
            "POST",
            f"{self.api_url}/sendMessage",
            json_body={
                "chat_id": int(chat_id),
                "text": self._render_html(content),
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )

    def _send_photo(self, chat_id: str, image: FilePayload) -> None:
        self._request(
            "POST",
            f"{self.api_url}/sendPhoto",
            data={"chat_id": int(chat_id)},
            files={"photo": (image.name, image.content, "image/png")},
        )

    def _send_media_group(
        self, chat_id: str, images: list[FilePayload]
    ) -> None:
        media = []
        files = {}
        for i, image in enumerate(images):
            attach_name = f"file{i}"
            media.append({"type": "photo", "media": f"attach://{attach_name}"})
            files[attach_name] = (image.name, image.content, "image/png")
        self._request(
            "POST",
            f"{self.api_url}/sendMediaGroup",
            data={"chat_id": int(chat_id), "media": json.dumps(media)},
            files=files,
        )

    def _send_images(
        self, chat_id: str, images: list[FilePayload], content: MessageContent
    ) -> None:
        # sendPhoto accepts <= 10 MB; bigger images go as documents
        oversized = [f for f in images if len(f.content) > PHOTO_MAX_BYTES]
        normal = [f for f in images if len(f.content) <= PHOTO_MAX_BYTES]
        if len(normal) == 1:
            self._send_photo(chat_id, normal[0])
        elif normal:
            batches = chunks(normal, MEDIA_GROUP_SIZE)
            # a trailing 1-item batch is invalid for sendMediaGroup (2-10)
            if len(batches[-1]) == 1:
                self._send_photo(chat_id, batches[-1][0])
                batches = batches[:-1]
            for batch in batches:
                self._send_media_group(chat_id, batch)
        for image in oversized:
            self._send_document(chat_id, image, content)

    def _send_document(
        self, chat_id: str, file: FilePayload, content: MessageContent | None
    ) -> None:
        # captions are plain text (no parse_mode) — no escaping
        caption = (content.title if content else file.name)[:CAPTION_LIMIT]
        self._request(
            "POST",
            f"{self.api_url}/sendDocument",
            data={"chat_id": int(chat_id), "caption": caption},
            files={"document": (file.name, file.content)},
        )

    def send(self, chat_id: str, content: MessageContent) -> None:
        self._send_message(chat_id, content)
        images = [f for f in content.files if f.kind == "image"]
        if images:
            self._send_images(chat_id, images, content)
        if any(f.kind != "image" for f in content.files):
            for file in content.files:
                if file.kind != "image":
                    self._send_document(chat_id, file, content)
        logger.info("Report delivered to Telegram chat %s", chat_id)
