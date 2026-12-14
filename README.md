# Pro Climate Dialer v8.0

Омноканальная AI-платформа продаж для ООО «Про Климат» (Владивосток).

Автоматические голосовые звонки через Yandex Realtime API, текстовый бот-продавец в MAX/Telegram, интеграция с Bitrix24.

## Архитектура

```
┌──────────────────────────────────────────────────────────────┐
│                     Сервер 1 (62.113.41.135)                 │
│                                                               │
│  ┌─────────────┐   ┌──────────────┐   ┌───────────────────┐ │
│  │  FreeSWITCH  │◄──│  AI Core     │──►│  Yandex Realtime  │ │
│  │  (ESL 8021)  │   │  CallHandler │   │  API (WebSocket)  │ │
│  └──────┬───────┘   └──────┬───────┘   └───────────────────┘ │
│         │                  │                                   │
│         │           ┌──────┴───────┐                          │
│         │           │  Scenario    │   ┌───────────────────┐ │
│         │           │  Engine +    │   │  Voice Humanizer   │ │
│         │           │  ПОАП        │   │  (fillers, pauses) │ │
│         │           └──────────────┘   └───────────────────┘ │
│         │                                                   │
│  ┌──────┴───────────────────────────────────────────────┐   │
│  │                   Middleware (FastAPI :8000)           │   │
│  │  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌─────────┐ │   │
│  │  │  Queue   │ │ Bitrix24 │ │ WhatCRM  │ │  Auth   │ │   │
│  │  │  Manager │ │ Client   │ │ (mock)   │ │  + JWT  │ │   │
│  │  └──────────┘ └──────────┘ └──────────┘ └─────────┘ │   │
│  └──────────────────────────────────────────────────────┘   │
│                          │                                    │
│  ┌───────────────────────┴───────────────────────────────┐   │
│  │                  SQLite WAL (db/ai_dialer.db)          │   │
│  └───────────────────────────────────────────────────────┘   │
│                                                               │
│  ┌───────────────────────────────────────────────────────┐   │
│  │                   Text Bot Seller                      │   │
│  │  ┌────────────┐  ┌──────────────┐  ┌──────────────┐  │   │
│  │  │  Handler   │  │   Cascade    │  │  Channel     │  │   │
│  │  │  (50 sess) │  │   Manager    │  │  Router      │  │   │
│  │  └────────────┘  └──────────────┘  └──────────────┘  │   │
│  └───────────────────────────────────────────────────────┘   │
└──────────────────────────────────────────────────────────────┘
```

## Структура проекта

```
/opt/ai-caller/
├── core/                   # Ядро телефонии
│   ├── esl_client.py       # FreeSWITCH ESL клиент
│   ├── realtime_client.py  # Yandex Realtime API (STT+GPT+TTS)
│   ├── call_handler.py     # Оркестрация звонка + ScenarioEngine + VoiceHumanizer
│   ├── audio_utils.py      # Утилиты работы с аудио (PCM/WAV/FIFO)
│   └── vad.py              # Детекция голосовой активности (Silero + Simple)
├── scenarios/              # Сценарии разговоров
│   ├── base.py             # FSM: ScenarioState, ScenarioTransition
│   ├── engine.py           # ScenarioEngine — управление состояниями
│   ├── poap.py             # ПОАП (Присоединение→Ответ→Аргументация→Призыв)
│   └── loader.py           # Загрузчик YAML-сценариев
├── middleware/              # API и интеграции
│   ├── app.py              # Инициализация приложения (singleton)
│   ├── api.py              # FastAPI маршруты (17 эндпоинтов)
│   ├── database.py         # SQLite WAL (calls_queue, deals_cache, callbacks, calls_history)
│   ├── models.py           # Pydantic модели данных
│   ├── queue.py            # Менеджер очереди звонков (max 1 параллельный)
│   ├── classifier.py       # Intent-классификатор ([INTENT:tag] + keywords)
│   ├── bitrix.py           # Bitrix24 REST API + OAuth2 + webhooks
│   ├── whatcrm.py          # WhatCRM (mock) + DEF-маршрутизация + каскад
│   └── auth.py             # API-key аутентификация + JWT
├── humanizer/              # Озвучивание речи
│   ├── humanizer.py        # VoiceHumanizer (fillers, pauses, emotions)
│   └── presets.py          # Пресеты: default, formal, friendly, empathetic
├── text_bot/               # Текстовый бот-продавец
│   ├── handler.py          # TextBotHandler (50 сессий, 24/7)
│   ├── cascade.py          # CascadeManager (MAX→Telegram→менеджер)
│   └── channel_router.py   # DEF-маршрутизация (МТС→MAX, остальные→Telegram)
├── ui/                     # Bitrix24 iframe
│   ├── templates/deal.html # Карточка сделки с кнопкой «Позвонить»
│   └── static/app.js       # JS логика iframe
├── tests/                  # Тесты (184 теста)
│   ├── unit/               # 6 модулей, ~100 тестов
│   ├── integration/        # 2 модуля, ~13 тестов
│   └── e2e/                # 1 модуль, 2 теста
├── deploy/                 # Деплой
│   ├── systemd/            # 2 service-файла
│   ├── nginx/              # Реверс-прокси + SSL
│   ├── cron/               # Ежедневная метрика
│   └── docker-compose.dev.yml
├── scripts/                # Утилиты
│   ├── init_db.py          # Создание таблиц SQLite
│   ├── load_def_codes.py   # Загрузка DEF-кодов
│   ├── generate_audio_cache.py  # Генерация аудиокэша через Yandex TTS
│   └── seed_scenarios.py   # Валидация и загрузка сценариев
├── config/
│   ├── settings.yaml       # Основной конфиг
│   └── scenarios/          # YAML-сценарии
│       ├── cold_call.yaml  # Холодный звонок (11 состояний)
│       ├── follow_up.yaml  # Перезвон (12 состояний)
│       └── confirmation.yaml # Подтверждение встречи (6 состояний)
├── main.py                 # Точка входа
├── requirements.txt        # Зависимости Python
└── .env.example            # Шаблон переменных окружения
```

## Ключевые возможности

### Голосовой ИИ-звонок
- Yandex Realtime API: STT → YandexGPT → TTS за один WebSocket
- Persona: Евгения/Женя, голос jane cheerful
- TTFA ≤ 450 мс через FIFO-стриминг
- Автоматическое распознавание намерений через [INTENT:tag]
- Запись разговоров в WAV 8kHz

### ПОАП-методология
- Присоединение → Ответ → Аргументация → Призыв
- Строго ОДНА попытка нажима (call_to_action)
- Автоматический переход к предложению мессенджера при отказе

### Сценарии (FSM)
- Холодный звонок: greeting → offer → objection_price (ПОАП) → appointment → confirm
- Перезвон: greeting_callback → recall_context → appointment
- Подтверждение: greeting_confirm → confirm_details → confirm
- Глобальные переходы: не_звоните → messenger_offer из любого состояния

### Текстовый бот-продавец
- MAX + Telegram через WhatCRM
- DEF-маршрутизация: МТС→MAX, остальные→Telegram
- Каскадная доставка: MAX 30 мин → Telegram 24 ч → задача менеджеру
- До 50 параллельных сессий, 24/7
- Эмодзи, сокращения, разделение длинных сообщений

### Bitrix24
- Local App (серверное): iframe в карточке сделки
- REST API: crm.deal.update, disk.file.upload
- Webhooks: ONCRMDEAL_UPDATE
- OAuth2 с автообновлением токенов

### Voice Humanizer
- 20% — filler-слова (эмм, ну, вот, значит)
- 15% — паузы (многоточия)
- 10% — естественные оговорки
- Эмоциональные маркеры по состоянию сценария

## Быстрый старт

### Требования
- Python 3.10+
- FreeSWITCH с ESL
- Telphin SIP-транк
- Yandex Cloud API Key + Folder ID

### Установка

```bash
# 1. Клонирование
git clone https://github.com/ybatkovsky-jpg/pro-climate-dialer.git
cd pro-climate-dialer

# 2. Создание venv
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# 3. Настройка окружения
cp .env.example .env
# Заполнить .env реальными ключами

# 4. Инициализация БД
python scripts/init_db.py
python scripts/seed_scenarios.py

# 5. Генерация аудиокэша (опционально)
python scripts/generate_audio_cache.py

# 6. Запуск
# Export .env through a trusted shell or service EnvironmentFile first.
set -a; source .env; set +a
python main.py
```

### Запуск через systemd

```bash
# Установка сервисов
cp deploy/systemd/*.service /etc/systemd/system/
systemctl daemon-reload
# Use exactly one middleware service; these units are alternatives, not companions.
systemctl enable fs-ai-dialer
systemctl start fs-ai-dialer
```

### Nginx

```bash
cp deploy/nginx/ai-dialer.conf /etc/nginx/sites-available/
ln -s /etc/nginx/sites-available/ai-dialer.conf /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
```

## API Endpoints

| Метод | Путь | Описание |
|-------|------|----------|
| POST | `/api/calls/start` | Запустить звонок |
| POST | `/api/calls/stop/{call_id}` | Остановить звонок |
| GET | `/api/calls/status/{call_id}` | Статус звонка |
| GET | `/api/calls/history` | История звонков |
| GET | `/api/queue` | Текущая очередь |
| POST | `/api/queue/add` | Добавить в очередь |
| DELETE | `/api/queue/{call_id}` | Удалить из очереди |
| GET | `/api/deals/{deal_id}` | Данные сделки |
| POST | `/api/callbacks` | Запланировать перезвон |
| GET | `/api/metrics/daily` | Метрики за день |
| GET | `/api/health` | Health check |
| GET | `/b24/install` | Установка Bitrix24 App |
| POST | `/b24/handler` | Webhook от Bitrix24 |
| GET | `/b24/deal/{deal_id}` | iframe сделки |
| POST | `/webhooks/whatcrm` | Входящее сообщение WhatCRM |
| POST | `/webhooks/whatcrm/status` | Статус доставки WhatCRM |

## Тестирование

```bash
# Все тесты
pytest tests/ -v

# Только unit
pytest tests/unit/ -v

# С покрытием
pytest tests/ --cov=. --cov-report=term-missing
```

## Конфигурация

Основной файл: `config/settings.yaml`

Переменные окружения (.env):
- `YANDEX_API_KEY` — ключ Yandex Cloud
- `YANDEX_FOLDER_ID` — ID каталога Yandex
- `API_KEY` — обязательный ключ аутентификации API
- `ESL_PASSWORD` — обязательный секрет FreeSWITCH ESL
- `B24_CLIENT_ID` — Client ID приложения Bitrix24
- `B24_CLIENT_SECRET` — Client Secret приложения Bitrix24
- `WHATCRM_API_TOKEN` — ключ WhatCRM API

## Лицензия

Частный проект ООО «Про Климат».

Legacy Asterisk/ARI/AMI and older unapproved agents are disabled. See [route inventory and operator rotation checklist](docs/A04_ROUTE_AND_SECRET_AUDIT.md). Production outbound remains blocked pending release gate. Do not deploy until the owner authorizes rotation and staging.
