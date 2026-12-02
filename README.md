# Messenger Notifications Plugin — Superset Alerts & Reports delivery to Pachca, Telegram, Max

### [🇷🇺 Русский](README.ru.md) | 🇬🇧 English

Adds a universal **Messenger** delivery method to Apache Superset **Alerts &
Reports**: scheduled screenshots of dashboards/charts (plus PDF/CSV and alert
texts) are delivered to a corporate messenger chat. Drivers shipped:
**Pachca** (pachca.com), **Telegram** (Bot API) and **Max** (max.ru).
Another messenger can be added as a driver module — without touching the
Superset core patch again.

Superset has no external hook for new notification recipient types, so this
plugin applies small **build-time unified patches** to the Superset 6.1.0
source tree (see `patches/`). The patches add one generic recipient type;
per-messenger logic lives in a separate Python package
(`pythonpath/messenger_notifications`) delivered to `/app/pythonpath`.

## Features

- New delivery method **Messenger** in the Alerts & Reports UI: pick a
  configured **channel** (e.g. «Пачка») and one or more **chat IDs**.
- Reports: dashboard/chart screenshots (PNG) and PDF/CSV attachments are
  uploaded and attached to the message.
- Alerts: condition results are sent as text.
- Driver architecture: `MESSENGER_CHANNELS` config + one driver module per
  messenger. A new messenger = new module in `drivers/` + one line in
  `DRIVERS` + a config entry.
- Each driver renders the report natively: Pachca/Max get markdown,
  Telegram gets HTML; chat-ID formats are validated per driver (Telegram
  group chats have negative IDs).
- Pachca: 3-step file upload (`POST /uploads` → presigned S3 POST →
  `POST /messages` with `files[]`), ≤10 files per message (batched),
  Bearer bot-token auth, rate-limit retry with the documented
  `Retry-After` escalation guard (no retry above 60 s).
- Telegram: `sendMessage` (HTML, 4096) + `sendPhoto`/`sendMediaGroup`
  (10 per group) + `sendDocument` for PDF/CSV; 429 retry honors
  `parameters.retry_after` from the response body.
- Max: raw-token `Authorization` header, per-file `POST /uploads` →
  multipart upload → message attachments; ≤12 images per message, file
  attachments sent as separate messages (API combination rules);
  `attachment.not.ready` retry with backoff. NOTE: Max dialogs render
  neither markdown/HTML links nor bare URLs, so the dashboard link is
  delivered as an **inline_keyboard button** ("Открыть в Superset")
  attached to the text message. platform-api2.max.ru serves a
  Mincifry-rooted TLS chain; the images already ship the Russian
  Trusted Root CA (see `certs/`) in a merged bundle via
  `REQUESTS_CA_BUNDLE` — no extra setup needed.

## Requirements

| Component | Value |
|-----------|-------|
| Apache Superset | 6.1.0 (source tree to patch) |
| Pachca bot | token with scopes `messages:create`, `uploads:write` |
| Celery | worker + beat running (reports are Celery tasks) |
| Playwright | `PLAYWRIGHT_REPORTS_AND_THUMBNAILS: True` (chromium in the image) |

## How the core patch works

`patches/*.patch` (unified diffs against pristine 6.1.0):

- `superset/reports/models.py` — `ReportRecipientType.MESSENGER = "Messenger"`
- `superset/reports/notifications/__init__.py` — imports `MessengerNotification`
- `superset/reports/notifications/messenger.py` — the notification class
  (new file, copied by `install.sh`); resolves channel + chat IDs, builds
  text/files, calls the driver
- `superset/reports/schemas.py` — `recipient_config_json.channel` field +
  required-field validation for Messenger recipients
- `superset/views/base.py` — adds `Messenger` to
  `ALERT_REPORTS_NOTIFICATION_METHODS` and exposes `MESSENGER_CHANNELS` via
  the common bootstrap when configured
- `superset-frontend/src/features/alerts/{types.ts, AlertReportModal.tsx,
  components/NotificationMethod.tsx, components/RecipientIcon.tsx}` —
  Messenger option, channel dropdown, chat-ID input, icon
- `superset-frontend/src/views/types.ts` — bootstrap typing

`install.sh` applies the patches with `patch -p1 --forward` and fails loudly
on upstream drift (e.g. a Superset version bump — regenerate the diffs in
that case).

## Installation (into a Superset source tree)

### Step 1. Clone the Superset repository (target version 6.1.0)

```bash
git clone --depth 1 --branch 6.1.0 https://github.com/apache/superset.git
```

### Step 2. Clone this plugin and run the installer

```bash
git clone https://github.com/Kami-sama322/superset-plugin-messenger-notifications.git
cd superset-plugin-messenger-notifications
./install.sh /path/to/superset
```

The script is idempotent and self-checks after applying.

### Step 3. Copy the driver package to the Python path

The Superset container image must contain the package at
`/app/pythonpath/messenger_notifications` (see `Dockerfile` in this repo).
For a non-Docker setup put it anywhere on `PYTHONPATH`.

### Step 4. Configuration (superset_config.py)

```python
import os

FEATURE_FLAGS = {
    "ALERT_REPORTS": True,
    "PLAYWRIGHT_REPORTS_AND_THUMBNAILS": True,
}

# Where the screenshot browser finds the Superset UI. Reports execute in
# the Celery WORKER, so the URL must be reachable from there (compose
# service name / k8s service in prod, not localhost of the web container).
# The _USER_FRIENDLY variant is only used for links inside messages.
WEBDRIVER_BASEURL = "http://superset:8088/"
WEBDRIVER_BASEURL_USER_FRIENDLY = "http://127.0.0.1:8088/"  # 127.0.0.1, not localhost: Telegram drops localhost links, Max buttons reject them

MESSENGER_CHANNELS = {
    "pachca": {
        "driver": "pachca",
        "label": "Пачка",                      # shown in the UI dropdown
        "bot_token": os.environ.get("PACHCA_BOT_TOKEN", ""),
        # "api_url": "https://api.pachca.com/api/shared/v1",  # optional
        # "timeout": 30,                                       # optional
    },
    "telegram": {
        "driver": "telegram",
        "label": "Telegram",
        "bot_token": os.environ.get("TELEGRAM_BOT_TOKEN", ""),
    },
    "max": {
        "driver": "max",
        "label": "Max",
        "access_token": os.environ.get("MAX_ACCESS_TOKEN", ""),
        # images ship the RU CA automatically (REQUESTS_CA_BUNDLE);
        # "verify" stays as an override for non-standard setups
        # "verify": "/path/to/russian-trusted-ca.pem",
    },
}
```

While `MESSENGER_CHANNELS` is empty the Messenger method stays hidden in the
UI (entries without a token are dropped by the sample configs). The channel
list is read by the web server AND the Celery worker — after changing it,
restart/recreate both (bootstrap data is cached for 60 s).

## Quick start with Docker (standalone stand)

```bash
docker compose build        # first build: clones Superset 6.1.0 + npm build (15–40 min)
docker compose up -d        # http://localhost:8088 — admin/admin (first start)
```

The stand runs 5 services: `superset` (web), `superset-worker`,
`superset-beat`, `redis` (Celery broker) and `postgres` (metadata DB).
Reports do not run without worker + beat, and the metadata DB must be
Postgres: on SQLite upstream Superset cannot execute reports at all
(celery serializes the task eta to an ISO string and the strict SQLite
DateTime binding rejects the report_execution_log insert).

Driver unit tests inside the running container:

```bash
docker compose exec superset python -m unittest discover \
    -s /app/pythonpath/messenger_notifications/tests -v
```

## How to use

1. **Pachca**: create a bot (Пачка → Интеграции → Боты → API tab) with
   scopes `messages:create` and `uploads:write`, add it to the chat;
   chat_id comes from the chat URL (`https://<space>.pachca.com/chats/<chat_id>`).
   Export `PACHCA_BOT_TOKEN`.
2. **Telegram**: create a bot via @BotFather, get the token; the bot must
   be able to message the chat (group/supergroup/channel — add it as
   member/admin). Chat IDs: personal = positive, groups/channels =
   negative (`-100…`). Get the ID e.g. via @userinfobot, a lookup bot, or
   `getUpdates` after any message in the chat. Export `TELEGRAM_BOT_TOKEN`.
3. **Max**: create a chat-bot (business.max.ru → Чат-боты) and add it to
   the chat as admin. There is no chat list API: capture `chat_id` once via
   the bot's updates (`GET /updates` or a `/subscriptions` webhook).
   Export `MAX_ACCESS_TOKEN`. TLS: the images already include the Russian
   Trusted Root CA needed for platform-api2.max.ru.
4. Tokens go into env (`.env` for docker compose), never into git.
5. In Superset open a dashboard → **Report** (or Alerts & Reports → new
   report): delivery method **Messenger** → channel → chat ID(s),
   comma-separated. Set a schedule and save.
6. On schedule the chat receives a message: report title, description, a
   link, and the dashboard screenshot attached.

Direct messages to yourself: **Telegram** — a personal chat with the bot is
just a positive chat_id (press Start on the bot first, e.g. get the id from
@userinfobot). **Max** — use your `user_id` from the bot's updates; when the
target is not a chat the driver automatically re-addresses the message as a
user dialog (only report creators can set recipients, and only users who
started the bot can receive DMs). In both cases the user must have started
the bot first.

Several chat IDs can be given (comma/semicolon-separated); each chat gets its
own message.

## Adding another messenger

1. Add `pythonpath/messenger_notifications/drivers/<name>.py` with a class
   subclassing `BaseDriver`, declaring `chat_id_pattern` and implementing
   `send(chat_id, content: MessageContent)`.
2. Register it in `DRIVERS` in `pythonpath/messenger_notifications/base.py`.
3. Add an entry to `MESSENGER_CHANNELS` in the config.

No Superset core/frontend changes, no patch regeneration.

## Package layout

```text
├── install.sh                      # applies patches + copies messenger.py
├── patches/                        # unified diffs vs pristine Superset 6.1.0
├── files/superset/reports/notifications/messenger.py   # new core file (copied)
├── pythonpath/messenger_notifications/
│   ├── base.py                     # MessageContent, errors, DRIVERS registry
│   ├── drivers/pachca.py           # Pachca API driver
│   ├── drivers/telegram.py        # Telegram Bot API driver
│   ├── drivers/max.py              # Max (max.ru) API driver
│   └── tests/                      # stdlib unittest, no extra deps
├── certs/                          # Russian Trusted Root CA (Mincifry),
│                                   # merged into the image CA bundle
├── Dockerfile                      # standalone stand (Superset 6.1.0 + patch)
├── docker-compose.yml              # web + worker + beat + redis + postgres
├── superset_config.py              # stand config (ALERT_REPORTS, channels)
├── .dockerignore
├── README.md / README.ru.md
└── LICENSE                         # Apache-2.0
```

## License

Apache-2.0 — see [LICENSE](LICENSE).
