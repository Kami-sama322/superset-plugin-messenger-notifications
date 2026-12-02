"""Driver framework for the Superset "Messenger" notification type.

Drivers live outside the Superset package (delivered via /app/pythonpath):
adding a new messenger means a new module under drivers/ plus an entry in
DRIVERS — no Superset core or frontend changes.
"""

import abc
import importlib
import re
from dataclasses import dataclass, field
from typing import ClassVar, Literal


@dataclass
class FilePayload:
    name: str
    content: bytes
    kind: Literal["image", "file"]


@dataclass
class MessageContent:
    """Structured report/alert content; each driver renders it natively."""

    title: str
    description: str | None = None
    text: str | None = None
    url: str | None = None
    files: list[FilePayload] = field(default_factory=list)


class MessengerError(Exception):
    """Base error for messenger drivers."""


class MessengerAuthError(MessengerError):
    """401/403 — bad token or missing bot scope."""


class MessengerParamError(MessengerError):
    """400/404/422 — invalid payload or chat ID."""


class MessengerSendError(MessengerError):
    """Transport/5xx/rate-limit failures."""


def chunks(items: list, size: int) -> list[list]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def truncate_utf8(value: str, max_bytes: int) -> str:
    """Truncate to a UTF-8 byte budget without splitting characters."""
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def escape_markdown(value: str) -> str:
    """Escape user-controlled text for the Pachca/Max markdown subset."""
    return re.sub(r"([\\`*_~\[\]])", r"\\\1", value)

def render_markdown(content: MessageContent, text_limit: int) -> str:
    """Render MessageContent in the Pachca markdown subset."""
    # the title doubles as the link when one exists — no duplicate text line
    if content.url:
        head = f"**[{escape_markdown(content.title)}]({content.url})**"
    else:
        head = f"**{escape_markdown(content.title)}**"
    parts = [head]
    if content.description:
        parts.append(escape_markdown(content.description))
    if content.text:
        parts.append(escape_markdown(content.text))
    return "\n".join(parts)[:text_limit]


class BaseDriver(abc.ABC):
    # chat ids must match this pattern; validated before any upload happens
    chat_id_pattern: ClassVar[re.Pattern] = re.compile(r"^\d+$")

    def __init__(self, config: dict) -> None:
        self.config = config

    @classmethod
    def validate_chat_id(cls, chat_id: str) -> None:
        if not cls.chat_id_pattern.match(chat_id):
            raise MessengerParamError(
                f"Invalid chat ID for {cls.__name__}: {chat_id}"
            )

    @abc.abstractmethod
    def send(self, chat_id: str, content: MessageContent) -> None:
        """Send the rendered content to a single chat."""


DRIVERS = {
    "pachca": "messenger_notifications.drivers.pachca.PachcaDriver",
    "telegram": "messenger_notifications.drivers.telegram.TelegramDriver",
    "max": "messenger_notifications.drivers.max.MaxDriver",
}


def get_driver(kind: str) -> type[BaseDriver]:
    if kind not in DRIVERS:
        raise ValueError(f"Unknown messenger driver: {kind}")
    module_path, cls_name = DRIVERS[kind].rsplit(".", 1)
    return getattr(importlib.import_module(module_path), cls_name)
