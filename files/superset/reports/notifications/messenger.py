# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.
import logging

from flask import current_app
from messenger_notifications import get_driver
from messenger_notifications.base import (
    FilePayload,
    MessageContent,
    MessengerAuthError,
    MessengerError,
    MessengerParamError,
)
from superset.reports.models import ReportRecipientType
from superset.reports.notifications.base import BaseNotification
from superset.reports.notifications.exceptions import (
    NotificationAuthorizationException,
    NotificationParamException,
    NotificationUnprocessableException,
)
from superset.utils import json
from superset.utils.core import recipients_string_to_list
from superset.utils.decorators import statsd_gauge

logger = logging.getLogger(__name__)

# Pachca rejects upload/file names over 255 chars, Max over 200; dashboard
# titles can be 500
MAX_FILE_BASE = 150

# Auth errors are permanent (token/scope), param errors are permanent
# (chat/payload) — only send errors are worth a retry by the scheduler.
_ERROR_MAP = {
    MessengerAuthError: NotificationAuthorizationException,
    MessengerParamError: NotificationParamException,
}


class MessengerNotification(BaseNotification):
    """Deliver report/alert via a configured messenger channel."""

    type = ReportRecipientType.MESSENGER

    def _get_recipient_config(self) -> dict:
        return json.loads(self._recipient.recipient_config_json or "{}")

    def _get_channel(self) -> dict:
        channels = current_app.config.get("MESSENGER_CHANNELS") or {}
        key = (self._get_recipient_config().get("channel") or "").strip()
        if not key:
            raise NotificationParamException("Messenger channel is required")
        if key not in channels:
            raise NotificationParamException(f"Unknown messenger channel: {key}")
        return channels[key]

    def _get_chat_ids(self) -> list[str]:
        target = self._get_recipient_config().get("target") or ""
        chat_ids = [c.strip() for c in recipients_string_to_list(target)]
        if not chat_ids:
            raise NotificationParamException("No chat IDs saved in the report")
        return chat_ids

    def _get_content(self) -> MessageContent:
        content = self._content
        base = content.name[:MAX_FILE_BASE]
        files = []
        for i, screenshot in enumerate(content.screenshots or []):
            files.append(
                FilePayload(
                    name=f"{base}-{i + 1}.png",
                    content=screenshot,
                    kind="image",
                )
            )
        if content.pdf:
            files.append(
                FilePayload(name=f"{base}.pdf", content=content.pdf, kind="file")
            )
        if content.csv:
            files.append(
                FilePayload(name=f"{base}.csv", content=content.csv, kind="file")
            )
        elif content.embedded_data is not None:
            # TEXT-format reports carry their result table only in
            # embedded_data — deliver it as a CSV attachment
            files.append(
                FilePayload(
                    name=f"{base}.csv",
                    content=content.embedded_data.to_csv(index=False).encode(),
                    kind="file",
                )
            )
        return MessageContent(
            title=content.name,
            description=content.description,
            text=content.text,
            url=content.url,
            files=files,
        )

    @statsd_gauge("reports.messenger.send")
    def send(self) -> None:
        channel = self._get_channel()
        chat_ids = self._get_chat_ids()
        driver_class = get_driver(channel.get("driver", ""))
        driver = driver_class(channel)
        # fail fast before any upload: validate every chat id for this driver
        for chat_id in chat_ids:
            try:
                driver_class.validate_chat_id(chat_id)
            except MessengerParamError as ex:
                raise NotificationParamException(str(ex)) from ex
        content = self._get_content()
        try:
            for chat_id in chat_ids:
                driver.send(chat_id, content)
        except MessengerError as ex:
            logger.error("Messenger delivery failed: %s", ex)
            exception_class = _ERROR_MAP.get(
                type(ex), NotificationUnprocessableException
            )
            raise exception_class(str(ex)) from ex
