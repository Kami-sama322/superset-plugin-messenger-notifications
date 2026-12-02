# Плагин Messenger Notifications — доставка отчётов Superset в Пачку, Telegram, Max

### 🇷🇺 Русский | [🇬🇧 English](README.md)

Добавляет универсальный метод доставки **Messenger** в «Отчёты и оповещения»
(Alerts & Reports) Apache Superset: скриншоты дашбордов/чартов по расписанию
(а также PDF/CSV и тексты алертов) приходят в чат корпоративного мессенджера.
Драйверы в комплекте: **Пачка** (pachca.com), **Telegram** (Bot API) и
**Max** (max.ru). Другой мессенджер добавляется как модуль-драйвер — без
повторного патча ядра Superset.

У Superset нет внешнего hook'а для новых типов получателей уведомлений,
поэтому плагин применяет небольшие **unified-патчи на этапе сборки** к
исходникам Superset 6.1.0 (см. `patches/`). Патчи добавляют один универсальный
тип получателя; логика конкретного мессенджера живёт в отдельном
Python-пакете (`pythonpath/messenger_notifications`), доставляемом в
`/app/pythonpath`.

## Возможности

- Новый метод доставки **Messenger** в UI отчётов: выбор настроенного
  **канала** (например, «Пачка») и одного или нескольких **chat_id**.
- Отчёты: скриншоты дашбордов/чартов (PNG) и вложения PDF/CSV загружаются и
  прикрепляются к сообщению.
- Алерты: результат проверки условия отправляется текстом.
- Архитектура драйверов: конфиг `MESSENGER_CHANNELS` + один модуль на
  мессенджер. Новый мессенджер = модуль в `drivers/` + строка в `DRIVERS` +
  запись в конфиге.
- Каждый драйвер рендерит отчёт нативно: Пачка/Max получают markdown,
  Telegram — HTML; форматы chat_id валидируются на уровне драйвера
  (у Telegram групповые chat_id отрицательные).
- Пачка: загрузка файла в 3 шага (`POST /uploads` → presigned S3 POST →
  `POST /messages` с `files[]`), ≤10 файлов на сообщение (батчинг),
  Bearer-токен бота, повтор при 429 с соблюдением эскалации `Retry-After`
  (не повторяем при > 60 с).
- Telegram: `sendMessage` (HTML, 4096) + `sendPhoto`/`sendMediaGroup`
  (до 10 в группе) + `sendDocument` для PDF/CSV и сверхразмерных фото;
  повтор при 429 по `parameters.retry_after` из тела ответа (один повтор,
  пауза не более 60 с, чтобы не подвешивать worker).
- Max: raw-токен в заголовке `Authorization` (без Bearer), на каждый файл
  `POST /uploads` → multipart-загрузка → attachments в сообщении; ≤12
  изображений на сообщение, файловые вложения — отдельными сообщениями
  (правила комбинирования API), retry с backoff на `attachment.not.ready`.
  ВАЖНО: диалоги Max не рендерят ссылки ни в markdown/HTML, ни голым
  URL, поэтому ссылка на дашборд доставляется **кнопкой**
  `inline_keyboard` («Открыть в Superset») к сообщению с текстом.
  platform-api2.max.ru работает поверх TLS-цепочки с корнем Минцифры;
  образы уже включают Russian Trusted Root CA (см. `certs/`) в
  объединённом бандле через `REQUESTS_CA_BUNDLE` — дополнительная
  настройка не нужна.

## Требования

| Компонент | Значение |
|-----------|----------|
| Apache Superset | 6.1.0 (исходники для патча) |
| Бот Пачки | токен со скоупами `messages:create`, `uploads:write` |
| Celery | запущенные worker + beat (отчёты — задачи Celery) |
| Playwright | `PLAYWRIGHT_REPORTS_AND_THUMBNAILS: True` (chromium в образе) |

## Как устроен патч ядра

`patches/*.patch` (unified diff'ы против чистого 6.1.0):

- `superset/reports/models.py` — `ReportRecipientType.MESSENGER = "Messenger"`
- `superset/reports/notifications/__init__.py` — импорт `MessengerNotification`
- `superset/reports/notifications/messenger.py` — класс нотификации (новый
  файл, копируется `install.sh`); определяет канал и chat_id'ы, собирает
  текст/файлы, вызывает драйвер
- `superset/reports/schemas.py` — поле `recipient_config_json.channel` +
  проверка обязательных полей для Messenger-получателей
- `superset/views/base.py` — добавляет `Messenger` в
  `ALERT_REPORTS_NOTIFICATION_METHODS` и отдаёт `MESSENGER_CHANNELS` через
  common bootstrap при наличии конфига
- `superset-frontend/src/features/alerts/{types.ts, AlertReportModal.tsx,
  components/NotificationMethod.tsx, components/RecipientIcon.tsx}` —
  опция Messenger, dropdown канала, поле chat_id, иконка
- `superset-frontend/src/views/types.ts` — типизация bootstrap

`install.sh` применяет патчи через `patch -p1 --forward` и громко падает при
дрейфе версий (например, после bump Superset — тогда диффы нужно
перегенерировать).

## Установка (в исходники Superset)

### Шаг 1. Клонируем исходники Superset (версия 6.1.0)

```bash
git clone --depth 1 --branch 6.1.0 https://github.com/apache/superset.git
```

### Шаг 2. Клонируем плагин и запускаем установку

```bash
git clone https://github.com/Kami-sama322/superset-plugin-messenger-notifications.git
cd superset-plugin-messenger-notifications
./install.sh /path/to/superset
```

Скрипт идемпотентен и самопроверяется после применения.

### Шаг 3. Копируем пакет драйверов в Python path

В образе контейнера Superset пакет должен лежать в
`/app/pythonpath/messenger_notifications` (см. `Dockerfile` этого
репозитория). Для запуска без Docker положите его в любое место из
`PYTHONPATH`.

### Шаг 4. Конфигурация (superset_config.py)

```python
import os

FEATURE_FLAGS = {
    "ALERT_REPORTS": True,
    "PLAYWRIGHT_REPORTS_AND_THUMBNAILS": True,
}

# Где браузер скриншотов ищет UI Superset. Отчёты исполняются в контейнере
# CELERY WORKER — URL должен быть достижим из него (имя compose-сервиса /
# k8s-сервис в проде, не localhost веб-контейнера). _USER_FRIENDLY-вариант
# используется только для ссылок в сообщениях.
WEBDRIVER_BASEURL = "http://superset:8088/"
WEBDRIVER_BASEURL_USER_FRIENDLY = "http://127.0.0.1:8088/"  # 127.0.0.1, не localhost: Telegram не линкует localhost, кнопки Max его отвергают

MESSENGER_CHANNELS = {
    "pachca": {
        "driver": "pachca",
        "label": "Пачка",                      # показывается в dropdown UI
        "bot_token": os.environ.get("PACHCA_BOT_TOKEN", ""),
        # "api_url": "https://api.pachca.com/api/shared/v1",  # опционально
        # "timeout": 30,                                       # опционально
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
        # CA Минцифры уже в образе (REQUESTS_CA_BUNDLE);
        # "verify" — только для нестандартных окружений
        # "verify": "/path/to/russian-trusted-ca.pem",
    },
}
```

Пока `MESSENGER_CHANNELS` пуст, метод Messenger скрыт в UI (записи без токена
отбрасываются примерными конфигами). Список каналов читают веб-сервер И
celery worker — после изменений перезапустить/пересоздать оба
(bootstrap-данные кэшируются 60 с).

## Быстрый старт через Docker (автономный стенд)

```bash
docker compose build        # первая сборка: clone Superset 6.1.0 + npm build (15–40 мин)
docker compose up -d        # http://localhost:8088 — admin/admin (первый старт)
```

Стенд поднимает 5 сервисов: `superset` (веб), `superset-worker`,
`superset-beat`, `redis` (брокер Celery) и `postgres` (БД метаданных).
Без worker + beat отчёты не работают; БД метаданных — именно Postgres:
на SQLite upstream-Superset не может исполнять отчёты вообще (celery
сериализует eta задачи в ISO-строку, строгий SQLite-драйвер отвергает
insert в report_execution_log).

Юнит-тесты драйвера в запущенном контейнере:

```bash
docker compose exec superset python -m unittest discover \
    -s /app/pythonpath/messenger_notifications/tests -v
```

## Как использовать

1. **Пачка**: создайте бота (Пачка → Интеграции → Боты → вкладка API) со
   скоупами `messages:create` и `uploads:write`, добавьте его в чат; chat_id —
   из URL чата (`https://<space>.pachca.com/chats/<chat_id>`). Экспортируйте
   `PACHCA_BOT_TOKEN`.
2. **Telegram**: создайте бота через @BotFather, получите токен; бот должен
   иметь возможность писать в чат (группу/супергруппу/канал — добавить его
   участником/админом). chat_id: у пользователей положительные, у групп и
   каналов — отрицательные (`-100…`); узнать можно через @userinfobot,
   lookup-бота или `getUpdates` после любого сообщения в чате. Экспортируйте
   `TELEGRAM_BOT_TOKEN`.
3. **Max**: создайте чат-бота (business.max.ru → Чат-боты) и добавьте его в
   чат с правами админа. Списка чатов в API нет — chat_id нужно получить
   один раз из апдейтов бота (`GET /updates` или webhook `/subscriptions`).
   Экспортируйте `MAX_ACCESS_TOKEN`. TLS: нужный корень Минцифры уже входит
   в образ для platform-api2.max.ru.
4. Токены — в env (`.env` для docker compose), никогда не в git.
5. В Superset откройте дашборд → **Отчёт** (или «Отчёты и оповещения» →
   новый отчёт): метод доставки **Messenger** → канал → chat_id (можно
   несколько через запятую). Задайте расписание и сохраните.
6. По расписанию в чат приходит сообщение: название отчёта, описание,
   ссылка и приложенный скриншот дашборда.

Личные сообщения (DM) самому себе: **Telegram** — личный чат с ботом это
просто положительный chat_id (сначала нажмите боту Start; id подскажет,
например, @userinfobot). **Max** — используйте свой `user_id` из апдейтов
бота; если цель не является чатом, драйвер автоматически переправит
сообщение как личный диалог (получатели задают только создатели отчётов,
и DM приходят лишь тем, кто начал диалог с ботом). В обоих случаях
пользователь должен сначала начать диалог с ботом.

Можно указать несколько chat_id (через запятую/точку с запятой) — каждый
чат получит своё сообщение.

## Добавление другого мессенджера

1. Добавьте `pythonpath/messenger_notifications/drivers/<name>.py` с классом
   — наследником `BaseDriver`, объявите `chat_id_pattern` и реализуйте
   `send(chat_id, content: MessageContent)`.
2. Зарегистрируйте его в `DRIVERS` в
   `pythonpath/messenger_notifications/base.py`.
3. Добавьте запись в `MESSENGER_CHANNELS` конфига.

Без правок ядра/фронта Superset, без перегенерации патчей.

## Структура пакета

```text
├── install.sh                      # применяет патчи + копирует messenger.py
├── patches/                        # unified diff'ы против чистого Superset 6.1.0
├── files/superset/reports/notifications/messenger.py   # новый файл ядра (копируется)
├── pythonpath/messenger_notifications/
│   ├── base.py                     # MessageContent, ошибки, реестр DRIVERS
│   ├── drivers/pachca.py           # драйвер Pachca API
│   ├── drivers/telegram.py         # драйвер Telegram Bot API
│   ├── drivers/max.py              # драйвер Max (max.ru) API
│   └── tests/                      # stdlib unittest, без внешних зависимостей
├── certs/                          # Russian Trusted Root CA (Минцифры),
│                                   # подмешивается в CA-bundle образа
├── Dockerfile                      # автономный стенд (Superset 6.1.0 + патч)
├── docker-compose.yml              # веб + worker + beat + redis + postgres
├── superset_config.py              # конфиг стенда (ALERT_REPORTS, каналы)
├── .dockerignore
├── README.md / README.ru.md
└── LICENSE                         # Apache-2.0
```

## Лицензия

Apache-2.0 — см. [LICENSE](LICENSE).
