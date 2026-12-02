"""Pachca driver: https://api.pachca.com/api/shared/v1 (Bearer bot token).

File flow (https://dev.pachca.com/api/file-uploads.md):
  1. POST /uploads                        -> presigned S3 form fields
  2. multipart POST to direct_url         -> no Authorization header,
                                             "file" field must be last
  3. POST /messages with files[] entries   -> key with ${filename} replaced

file_type is only set for images: the docs allow omitting it (extension is
auto-detected) and "file" would force a plain-file card for images.
"""

import logging
import time
from typing import Any

import requests

from messenger_notifications.base import (
    BaseDriver,
    FilePayload,
    MessageContent,
    MessengerAuthError,
    MessengerParamError,
    MessengerSendError,
    chunks,
    render_markdown,
    truncate_utf8,
)

logger = logging.getLogger(__name__)

DEFAULT_API_URL = "https://api.pachca.com/api/shared/v1"
MAX_FILES_PER_MESSAGE = 10  # Pachca API limit
# API cap is 40 000 UTF-8 BYTES — enforce bytes, not chars (Cyrillic = 2
# bytes/char and escapes add ASCII overhead)
TEXT_LIMIT_BYTES = 39000
# 429 with Retry-After > 60 s means the daily cap/overload guard kicked in:
# each retry during the pause escalates it 1->24 h, so never retry then.
MAX_RATE_LIMIT_RETRY_AFTER = 60


class PachcaDriver(BaseDriver):
    def __init__(self, config: dict) -> None:
        super().__init__(config)
        self.api_url = (config.get("api_url") or DEFAULT_API_URL).rstrip("/")
        self.bot_token = config["bot_token"]
        self.timeout = config.get("timeout", 30)

    @staticmethod
    def _parse_retry_after(value: str | None) -> int:
        try:
            seconds = int(value or MAX_RATE_LIMIT_RETRY_AFTER)
        except ValueError:
            # HTTP-date or malformed header: assume the worst and do not retry
            return MAX_RATE_LIMIT_RETRY_AFTER + 1
        return max(0, seconds)

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: dict | None = None,
        data: dict | None = None,
        files: dict | None = None,
        retry_429: bool = True,
    ) -> requests.Response:
        try:
            resp = requests.request(
                method,
                url,
                headers=headers,
                json=json_body,
                data=data,
                files=files,
                timeout=self.timeout,
            )
        except requests.RequestException as ex:
            raise MessengerSendError(str(ex)) from ex
        if resp.status_code in (401, 403):
            raise MessengerAuthError(f"{resp.status_code}: {resp.text[:500]}")
        # 404 covers unknown chats and stale upload URLs — both permanent
        if resp.status_code in (400, 404, 422):
            raise MessengerParamError(f"{resp.status_code}: {resp.text[:500]}")
        if resp.status_code == 429:
            retry_after = self._parse_retry_after(resp.headers.get("Retry-After"))
            if retry_429 and retry_after <= MAX_RATE_LIMIT_RETRY_AFTER:
                time.sleep(retry_after)
                return self._request(
                    method,
                    url,
                    headers=headers,
                    json_body=json_body,
                    data=data,
                    files=files,
                    retry_429=False,
                )
            raise MessengerSendError(f"429 rate limit: {resp.text[:500]}")
        if resp.status_code >= 400:
            raise MessengerSendError(f"{resp.status_code}: {resp.text[:500]}")
        return resp

    def _auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.bot_token}"}

    def _upload_file(self, file: FilePayload) -> dict[str, Any]:
        upload = self._request(
            "POST",
            f"{self.api_url}/uploads",
            headers=self._auth_headers(),
        ).json()
        key = upload["key"].replace("${filename}", file.name)
        form = {k: v for k, v in upload.items() if k != "direct_url"}
        form["key"] = key
        self._request(
            "POST",
            upload["direct_url"],
            data=form,
            files={"file": (file.name, file.content)},
        )
        entry: dict[str, Any] = {
            "key": key,
            "name": file.name,
            "size": len(file.content),
        }
        if file.kind == "image":
            entry["file_type"] = "image"
        return entry

    def _post_message(
        self, chat_id: str, text: str, file_entries: list[dict[str, Any]]
    ) -> None:
        message: dict[str, Any] = {
            "entity_type": "discussion",
            "entity_id": int(chat_id),
        }
        if text:
            message["content"] = text
        if file_entries:
            message["files"] = file_entries
        self._request(
            "POST",
            f"{self.api_url}/messages",
            headers=self._auth_headers(),
            json_body={"message": message},
        )

    def send(self, chat_id: str, content: MessageContent) -> None:
        # byte budget is the real API cap; the char pre-cut bounds work
        text = truncate_utf8(
            render_markdown(content, TEXT_LIMIT_BYTES * 2), TEXT_LIMIT_BYTES
        )
        file_entries = [self._upload_file(f) for f in content.files]
        batches = list(chunks(file_entries, MAX_FILES_PER_MESSAGE)) or [[]]
        for batch in batches:
            self._post_message(chat_id, text, batch)
        logger.info("Report delivered to Pachca chat %s", chat_id)
