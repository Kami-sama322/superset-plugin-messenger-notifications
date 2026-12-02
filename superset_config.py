import os

from superset.config import TALISMAN_CONFIG as DEFAULT_TALISMAN_CONFIG
from superset.config import CeleryConfig as UpstreamCeleryConfig

DEBUG = True
LOG_LEVEL = "INFO"

TEMPLATES_AUTO_RELOAD = True

ALLOWED_EXTENSIONS = {"csv", "tsv", "txt", "json"}
ALLOW_DATA_UPLOAD = True

ENABLE_CORS = True
CORS_OPTIONS = {
    "supports_credentials": True,
    "allow_headers": ["*"],
    "resources": {"*": {"origins": "*"}},
}

PREVENT_UNSAFE_DB_CONNECTIONS = False

# Metadata DB: Postgres (like production). A SQLite stand cannot execute
# reports at all: upstream celery JSON-serializes the reports task eta to an
# ISO string and the strict SQLite DateTime binding rejects the
# report_execution_log insert (known upstream behavior on SQLite).
SQLALCHEMY_DATABASE_URI = os.environ.get(
    "SUPERSET_DB_URI",
    "postgresql+psycopg2://superset:superset@postgres:5432/superset",
)

WTF_CSRF_ENABLED = False

FEATURE_FLAGS = {
    # Alerts & Reports: without the flag the scheduler task exits early and
    # the "Alerts & Reports" UI is hidden.
    "ALERT_REPORTS": True,
    # Screenshots via Playwright (chromium is installed in the image);
    # the default Selenium path needs a Firefox+geckodriver that the
    # image does not have.
    "PLAYWRIGHT_REPORTS_AND_THUMBNAILS": True,
}
SUPERSET_WEBSERVER_TIMEOUT = 300

# Screenshot driver. Reports execute in the CELERY WORKER container, so the
# URL must be reachable from there: use the compose service name, not
# localhost. The user-friendly variant is only used for links in messages.
WEBDRIVER_BASEURL = "http://superset:8088/"
WEBDRIVER_BASEURL_USER_FRIENDLY = "http://127.0.0.1:8088/"  # localhost: TG не линкует, Max отвергает в кнопках; 127.0.0.1 принимают оба

TALISMAN_ENABLED = True
TALISMAN_CONFIG = DEFAULT_TALISMAN_CONFIG.copy()
TALISMAN_DEV_CONFIG = TALISMAN_CONFIG.copy()

# ---------------------------------------------------------------------------
# Messenger delivery channels for Alerts & Reports.
# Each entry: driver (module in /app/pythonpath/messenger_notifications),
# human label for the UI dropdown and driver-specific settings.
# Entries without a token are dropped, so a messenger stays hidden in the UI
# instead of failing 401 at delivery time. The channel list is read by web
# AND worker — after changing it, restart/recreate both.
# ---------------------------------------------------------------------------
_PACHCA_BOT_TOKEN = os.environ.get("PACHCA_BOT_TOKEN", "")
_TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
_MAX_ACCESS_TOKEN = os.environ.get("MAX_ACCESS_TOKEN", "")

MESSENGER_CHANNELS = {}
if _PACHCA_BOT_TOKEN:
    MESSENGER_CHANNELS["pachca"] = {
        "driver": "pachca",
        "label": "Пачка",
        "bot_token": _PACHCA_BOT_TOKEN,
        # "api_url": "https://api.pachca.com/api/shared/v1",  # optional
        # "timeout": 30,                                      # optional
    }
if _TELEGRAM_BOT_TOKEN:
    MESSENGER_CHANNELS["telegram"] = {
        "driver": "telegram",
        "label": "Telegram",
        "bot_token": _TELEGRAM_BOT_TOKEN,
        # "api_url": "https://api.telegram.org",  # optional
    }
if _MAX_ACCESS_TOKEN:
    MESSENGER_CHANNELS["max"] = {
        "driver": "max",
        "label": "Max",
        "access_token": _MAX_ACCESS_TOKEN,
        # platform-api2.max.ru serves a Mincifry-rooted TLS chain: mount the
        # RU CA bundle into the container and point "verify" at it.
        # "verify": "/path/to/russian-trusted-ca.pem",
        # "verify": False,  # insecure, local experiments only
    }

# Celery: Alerts & Reports execution requires a worker and beat. Subclass the
# upstream CeleryConfig and override only the broker/backend — the class
# already carries imports, beat_schedule (incl. expires), task_annotations
# and worker_prefetch_multiplier; a dict override would drop them.
class CeleryConfig(UpstreamCeleryConfig):  # pylint: disable=too-few-public-methods
    broker_url = "redis://redis:6379/1"
    result_backend = "redis://redis:6379/2"


CELERY_CONFIG = CeleryConfig
