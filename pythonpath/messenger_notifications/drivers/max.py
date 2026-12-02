"""Max messenger driver: https://platform-api2.max.ru (Bot API, dev.max.ru).

Facts (https://dev.max.ru/docs-api/):
- Auth: raw bot access token in the Authorization header, NO Bearer prefix.
- POST /messages?chat_id=<id> (personal dialogs: ?user_id=<id>): JSON body
  {text, attachments, format}; text <= 4000 chars; "markdown"/"html".
  The driver tries chat_id first and falls back to user_id on 404, so DMs
  work by simply using the user_id as the recipient.
- Uploads: POST /uploads?type=image|file -> {"url", "token?"};
  then multipart POST to url with field "data"; the token arrives either in
  the /uploads response or in the upload response (image: nested in
  photos.photoIds.token, file: top-level) — take whichever carries it.
- Combination rules: <= 12 images per message; "file" attachments are
  exactly one per message and never mix with images.
- "attachment.not.ready" (400) right after upload: retry with backoff.
- Rate limit: 2 messages/sec per chat.
- TLS: platform-api2.max.ru requires the Russian Trusted Root CA (Mincifry)
  in the trust store; pass a CA bundle path via the "verify" config key.
- Chat/user ids are only obtainable via a webhook (/subscriptions) or
  GET /updates.
"""

import logging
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
    escape_markdown,
)

logger = logging.getLogger(__name__)

DEFAULT_API_URL = "https://platform-api2.max.ru"
TEXT_LIMIT = 4000  # API cap, characters
IMAGES_PER_MESSAGE = 12  # combination rule; "file" never mixes with images
NOT_READY_RETRIES = 5
NOT_READY_BACKOFF = 1.0  # seconds, doubled per attempt
INTER_MESSAGE_DELAY = 0.6  # docs cap: 2 messages/sec per chat


def _find_token(payload) -> str | None:
    """Locate the upload token in an arbitrary API response shape."""
    if isinstance(payload, dict):
        if isinstance(payload.get("token"), str) and payload["token"]:
            return payload["token"]
        for value in payload.values():
            found = _find_token(value)
            if found:
                return found
    elif isinstance(payload, list):
        for value in payload:
            found = _find_token(value)
            if found:
                return found
    return None


class MaxDriver(BaseDriver):
    def __init__(self, config: dict) -> None:
        super().__init__(config)
        self.api_url = (config.get("api_url") or DEFAULT_API_URL).rstrip("/")
        self.bot_token = config["access_token"]
        # Mincifry CA: path to a CA bundle (or False to disable verification)
        self.verify = config.get("verify", True)
        self.timeout = config.get("timeout", 30)

    def _headers(self) -> dict[str, str]:
        # raw token, no Bearer prefix
        return {"Authorization": self.bot_token}

    def _post_message(self, chat_id: str, body: dict) -> None:
        ident = int(chat_id)
        # chats are addressed by chat_id; personal dialogs with the bot —
        # by user_id. A numeric target that is not a chat is retried once
        # as a user dialog, so DMs work transparently.
        param_name = "chat_id"
        attempt = 0
        while True:
            try:
                resp = requests.post(
                    f"{self.api_url}/messages",
                    params={param_name: ident},
                    headers=self._headers(),
                    json=body,
                    timeout=self.timeout,
                    verify=self.verify,
                )
            except requests.RequestException as ex:
                raise MessengerSendError(str(ex)) from ex
            if resp.status_code in (401, 403):
                raise MessengerAuthError(f"{resp.status_code}: {resp.text[:500]}")
            if resp.status_code == 429:
                # no documented Retry-After semantics — never auto-retry
                raise MessengerSendError(f"429 rate limit: {resp.text[:500]}")
            if resp.status_code >= 500:
                raise MessengerSendError(f"{resp.status_code}: {resp.text[:500]}")
            if resp.status_code == 404 and param_name == "chat_id":
                param_name = "user_id"
                continue
            if resp.status_code >= 400:
                code = ""
                try:
                    code = resp.json().get("code", "")
                except requests.RequestException:
                    pass
                if (
                    code == "attachment.not.ready"
                    and attempt < NOT_READY_RETRIES
                ):
                    time.sleep(NOT_READY_BACKOFF * (2**attempt))
                    attempt += 1
                    continue
                raise MessengerParamError(f"{resp.status_code}: {resp.text[:500]}")
            return

    def _upload_file(self, file: FilePayload) -> dict:
        upload_type = "image" if file.kind == "image" else "file"
        try:
            resp = requests.post(
                f"{self.api_url}/uploads",
                params={"type": upload_type},
                headers=self._headers(),
                timeout=self.timeout,
                verify=self.verify,
            )
        except requests.RequestException as ex:
            raise MessengerSendError(str(ex)) from ex
        if resp.status_code in (401, 403):
            raise MessengerAuthError(f"uploads {resp.status_code}: {resp.text[:500]}")
        if resp.status_code in (400, 404, 422):
            raise MessengerParamError(
                f"uploads {resp.status_code}: {resp.text[:500]}"
            )
        if resp.status_code >= 400:
            raise MessengerSendError(
                f"uploads {resp.status_code}: {resp.text[:500]}"
            )
        upload = resp.json()
        token = _find_token(upload)
        upload_url = upload.get("url")
        if not upload_url:
            # never dump the response: it may carry the upload token
            raise MessengerSendError(
                f"Max /uploads returned no url: keys={sorted(upload)}"
            )
        try:
            file_resp = requests.post(
                upload_url,
                files={"data": (file.name, file.content)},
                timeout=self.timeout,
                verify=self.verify,
            )
        except requests.RequestException as ex:
            raise MessengerSendError(str(ex)) from ex
        if file_resp.status_code >= 400:
            raise MessengerSendError(
                f"upload {file_resp.status_code}: {file_resp.text[:500]}"
            )
        if not token:
            try:
                token = _find_token(file_resp.json())
            except requests.RequestException:
                token = None
        if not token:
            raise MessengerSendError(f"Max upload returned no token for {file.name}")
        attachment_type = "image" if file.kind == "image" else "file"
        return {"type": attachment_type, "payload": {"token": token}}

    @staticmethod
    def _link_button(content: MessageContent) -> dict | None:
        # Max dialogs do not render markdown/HTML links nor auto-linkify
        # bare URLs — an inline_keyboard button is the only reliable way
        if not content.url:
            return None
        return {
            "type": "inline_keyboard",
            "payload": {
                "buttons": [
                    [
                        {
                            "type": "link",
                            "text": "Открыть в Superset",
                            "url": content.url,
                        }
                    ]
                ]
            },
        }

    def _render_text(self, content: MessageContent) -> str:
        # no [..](..) link syntax: Max ignores it — the URL goes to a button
        parts = [f"**{escape_markdown(content.title)}**"]
        if content.description:
            parts.append(escape_markdown(content.description))
        if content.text:
            parts.append(escape_markdown(content.text))
        return "\n".join(parts)[:TEXT_LIMIT]

    def send(self, chat_id: str, content: MessageContent) -> None:
        text = self._render_text(content)
        title = f"**{escape_markdown(content.title)}**"[:TEXT_LIMIT]
        images = [self._upload_file(f) for f in content.files if f.kind == "image"]
        docs = [self._upload_file(f) for f in content.files if f.kind != "image"]
        # the link button rides along with the message that carries the text
        button = self._link_button(content)

        if not images:
            # text goes with the first message; with no images it must be
            # sent on its own BEFORE the per-file messages (files never mix
            # with images, and one "file" per message)
            body = {"text": text, "format": "markdown"}
            if button:
                body["attachments"] = [button]
            self._post_message(chat_id, body)
            if not docs:
                logger.info("Report delivered to Max chat %s", chat_id)
                return
        else:
            for i, batch in enumerate(chunks(images, IMAGES_PER_MESSAGE)):
                if i == 0 and button:
                    # <=12 media + exactly one keyboard is a valid combo
                    batch = batch + [button]
                self._post_message(
                    chat_id,
                    {
                        "text": text if i == 0 else "",
                        "attachments": batch,
                        "format": "markdown",
                    },
                )
                time.sleep(INTER_MESSAGE_DELAY)
        # "file" attachments: exactly one per message, never with images
        for doc in docs:
            self._post_message(
                chat_id,
                {"text": title, "attachments": [doc], "format": "markdown"},
            )
            time.sleep(INTER_MESSAGE_DELAY)
        logger.info("Report delivered to Max chat %s", chat_id)
