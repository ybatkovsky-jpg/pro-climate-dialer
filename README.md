# Pro Climate AI Sales Platform

> Платформа ООО «Про Климат» для проектирования, подготовки и проверки голосовых продаж. Voice Scenario Studio + голосовое ядро + интеграционный контур.

**Текущий статус: офлайн-инженерная приёмка пройдена в согласованном объёме. Коммерческая эксплуатация не разрешена.** Реальные звонки, внешняя AI-генерация, CRM-записи и фактические списания не входят в принятую офлайн-UAT.

[![Voice stability offline](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/workflows/voice-stability.yml/badge.svg?branch=main)](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/workflows/voice-stability.yml) [![Studio frontend](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/workflows/studio-frontend.yml/badge.svg?branch=main)](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/workflows/studio-frontend.yml)

## 1. Назначение

Единый цикл подготовки голосовых продаж: от утверждённой базы знаний и сценария до записи реплик, тестовой публикации, симуляции, планирования кампании и анализа результатов. Рабочая студия позволяет готовить и проверять сценарии без подключения телефонии и без расходов на внешние сервисы.

Платформа состоит из двух контуров: независимой офлайн-студии и ранее разработанного голосового ядра с операционными инструментами для последующих контролируемых испытаний. Наличие адаптера или исходного кода не означает, что соответствующая интеграция принята для реальной эксплуатации.

## 2. Реализованные возможности

| Подсистема | Возможности и текущие границы |
| --- | --- |
| Студия сценариев (F02–F04) | Организации, роли, авторизация, визуальный редактор графа, проверки, версии и утверждение текста. |
| Генерация (F05) | Бриф, варианты вступлений, возражения, явное применение результата к черновику. По умолчанию детерминированный mock; внешний AI-адаптер требует отдельной проверки. |
| База знаний (F06) | Карточки, источники, проверка и утверждение версий; не утверждённые знания не становятся подтверждённым источником генерации. |
| Запись и аудиобиблиотека (F07–F08) | Браузерная запись, импорт WAV, прослушивание и перезапись, назначения дикторам, согласие, проверка качества и подготовка PCM 8 кГц в приватном хранилище. |
| Маршрутизация и симуляция (F09–F10) | Воспроизведение закреплённых клипов, маршруты, перебивание, офлайн-публикация и история тестов. Намерение и уверенность задаются вручную; аудиовход синтетический. |
| Кампании (F11) | Импорт учебных контактов, основания, стоп-лист, расписание, лимиты и бюджет, dry-run и офлайн-назначения. Отправки звонков нет. |
| Эксперименты (F12) | Проектирование A/B-проверок, распределение, статистические параметры и аналитика. Нет реального выполнения кампаний. |
| Опыт и предложения (F13–F14) | Доказательства из тестовых результатов, анализ, предложения об изменениях, согласование и создание новой неутверждённой версии. |
| CRM и финансы (F15) | Fake-адаптер, локальные привязки и операции, подтверждение результатов, плановые затраты, атрибуция выручки и маржи. Не фактические платежи или бухгалтерский учёт. |
| Аудит и устойчивость (F16) | Проверки безопасности, ролей, восстановления, браузерного интерфейса и Git-истории; остаточные риски перечислены ниже. |

Денежные поля и отчёты показывают рубли (₽, до шести десятичных знаков); API и БД используют целые микро-рубли. Нулевая сумма и отсутствие данных различаются.

## 3. Архитектура

```mermaid
flowchart TD
    UI[Voice Studio: React / TypeScript] -->|same-origin /studio/api/v1| API[FastAPI: отдельная Studio API]
    API --> AUTH[Роли, сессии, CSRF, аудит]
    API --> SC[Сценарии, версии, знания]
    API --> GEN[Mock-генератор по умолчанию]
    API --> AUDIO[Запись, QC, публикация PCM]
    API --> SIM[Офлайн-симуляция]
    API --> CAM[Кампании, эксперименты, предложения]
    API --> FIN[Fake CRM, финансовая атрибуция]
    AUTH --> DB[(SQLite Studio)]
    SC --> DB
    GEN --> DB
    AUDIO --> DB
    AUDIO --> STORE[(Приватное аудиохранилище)]
    SIM --> DB
    CAM --> DB
    FIN --> DB
    subgraph VOICE[Отдельный голосовой и интеграционный контур]
      CORE[Voice core / FreeSWITCH ESL]
      MW[Middleware / очередь / CRM]
      CORE <--> MW
    end
    SIM -.->|офлайн media seam| CORE
```

Studio не запускает телефонию, не использует боевую БД и не разрешает коммерческие вызовы. Отдельная Studio API и Vite dev-сервер привязаны к loopback. Голосовой контур содержит ранее реализованные компоненты FreeSWITCH, облачных и локальных голосовых адаптеров, а также интеграционные и эксплуатационные процедуры. Реальная сквозная работа требует отдельной приёмки.

| Компонент | Стек |
| --- | --- |
| Frontend | React 19.1.1, TypeScript 5.9.3, Vite 6.4.6 |
| Backend | Python 3.12 (CI), FastAPI 0.133.0, Starlette 1.3.1, Uvicorn 0.48.0 |
| Данные | SQLite, версионируемые миграции, приватные файлы аудио |
| Аудио | MediaRecorder, PCM, PyAV 16.0.1; локальная лаборатория голосовых адаптеров |
| Телефония / CRM | FreeSWITCH ESL, предусмотренные адаптеры телефонии и Bitrix24; live-допуск закрыт |
| Тесты | pytest 9.0.3, unittest, Playwright 1.58.2, Chromium |

Node.js 22.16.0 и npm 10.9.2 закреплены текущим frontend-проектом и CI. Это проверенный стек, а не заявление об отсутствии уязвимостей или о поддержке всех версий ОС.

## 4. Структура репозитория

```text
frontend/voice-studio/  # интерфейс, редакторы, browser E2E
voice_studio/           # отдельная API, доменная логика, SQLite, аудио
core/                   # голосовое ядро, ESL, аудио и runtime
middleware/             # очередь, CRM, API и интеграции
scenarios/              # ранее разработанный сценарный движок
humanizer/              # компоненты подготовки речи
text_bot/               # ранее разработанный текстовый контур
ui/                     # legacy-интерфейс Bitrix24, не Voice Studio
scripts/                # операторские проверки, бэкап, лаборатория, аудит
tests/                  # unit, integration и E2E Python
deploy/                 # исторические конфигурации сервисов и reverse proxy
docs/                   # архитектура, приёмка, риски, операторские процедуры
.github/workflows/      # офлайн CI и browser CI
```

## 5. Быстрый старт: локальная офлайн Studio

Только новый изолированный стенд и синтетические данные. Не выполнять эти инструкции в действующем checkout или с существующими БД. Для полноценной эксплуатации нужен отдельный операторский план. Для офлайн Studio не требуются Telphin, FreeSWITCH, реальные API-ключи, CRM или платная AI-модель.

### 5.1. Подготовка

Установите Git, Python 3.12, Node.js 22.16.0 и npm 10.9.2. Клонируйте репозиторий в отдельный каталог:

```sh
git clone https://github.com/ybatkovsky-jpg/pro-climate-dialer.git
cd pro-climate-dialer
```

Запускать следует из проверенного коммита, а не предполагать, что любой новый HEAD автоматически принят.

### 5.2. API: Linux (Bash)

В терминале из корня репозитория:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m pip check

# Отдельный приватный каталог только для этого нового стенда.
LAB_DIR=$(mktemp -d)
chmod 700 "$LAB_DIR"
export STUDIO_DB_PATH="$LAB_DIR/studio.db"
export DB_PATH="$LAB_DIR/unused-middleware.db"
export STUDIO_STAGING_STATE_PATH="$LAB_DIR/unused-staging.db"
export STATE="$STUDIO_STAGING_STATE_PATH"
export STUDIO_GENERATION_PROVIDER=mock
export STUDIO_ALLOW_EXTERNAL_GENERATION=0

python -m voice_studio.operator initialize
python -m voice_studio.operator bootstrap-admin --organization "Учебная компания" --login studio-owner
python -m voice_studio.app
```

### 5.3. API: Windows (PowerShell)

Локальный офлайн-стенд, не эквивалент production-защите POSIX-хранилища. Используйте приватный каталог своего пользователя и ограничьте доступ к нему.

```powershell
py -3.12 -m venv .venv
$python = Join-Path (Get-Location) '.venv\Scripts\python.exe'
& $python -m pip install -r requirements.txt
& $python -m pip check

$lab = Join-Path $env:LOCALAPPDATA ('pro-climate-studio-lab-' + [guid]::NewGuid().ToString())
New-Item -ItemType Directory -Path $lab | Out-Null
$env:STUDIO_DB_PATH = Join-Path $lab 'studio.db'
$env:DB_PATH = Join-Path $lab 'unused-middleware.db'
$env:STUDIO_STAGING_STATE_PATH = Join-Path $lab 'unused-staging.db'
$env:STATE = $env:STUDIO_STAGING_STATE_PATH
$env:STUDIO_GENERATION_PROVIDER = 'mock'
$env:STUDIO_ALLOW_EXTERNAL_GENERATION = '0'

& $python -m voice_studio.operator initialize
& $python -m voice_studio.operator bootstrap-admin --organization "Учебная компания" --login studio-owner
& $python -m voice_studio.app
```

Bootstrap интерактивно запрашивает пароль дважды (12–128 символов) и выполняется только для новой БД без пользователей. Дефолтных учётных данных нет. Для повторного запуска используйте те же абсолютные пути к файлам и не повторяйте bootstrap; при проверке перезапуска не создавайте новый каталог. Файлы `unused-*` — выделенные пути исключительно для нового изолированного стенда; на существующей установке необходимо указывать фактические защищаемые пути. См. [F02 — операторская инструкция](docs/F02_STUDIO_FOUNDATION.md).

### 5.4. Интерфейс: второй терминал

Из корня того же checkout:

```sh
cd frontend/voice-studio
npm ci
npm run build
npm run dev
```

Откройте http://localhost:5173/ в Chrome и войдите под созданным владельцем. API работает на `127.0.0.1:8081`, Vite на `127.0.0.1:5173`, прокси для `/studio/api/v1` настроен в `vite.config.ts`.

Проверка API: http://127.0.0.1:8081/studio/api/v1/health — ожидается `{"status":"ok","mode":"offline"}` после успешной инициализации. Условия браузерной записи и secure cookies проверяйте в используемом браузере. Первый владелец создаётся через CLI; тестовые дополнительные роли создаёт отдельная E2E-фикстура, это не публичный API регистрации пользователей.

Не публикуйте Vite dev-сервер в интернете и не расширяйте Host/CORS/CSRF-политику ради удалённого запуска. Остановить оба процесса можно Ctrl+C; каталог стенда сохраняется для проверки данных и восстановления.

## 6. Тестирование и CI

Для автоматического регресса сначала остановите ручной стенд: Playwright сам поднимает временный API и Vite на портах 8081 и 5173, с отдельной синтетической БД.

Из корня репозитория, в Python 3.12 venv:

```sh
python -m pip install -r requirements-test.txt
python -m pip check
python -m unittest tests.unit.test_case_collisions
python scripts/check_case_collisions.py
python -m pytest --collect-only -q tests/unit tests/integration tests/e2e
python -m pytest -q tests/unit tests/integration tests/e2e
```

Для frontend-тестов Python из этого venv должен быть доступен как `python` в PATH (на Windows активируйте venv либо добавьте его Scripts в PATH текущего терминала).

```sh
cd frontend/voice-studio
npm ci
npm run build
npx playwright install chromium
npm test
```

На Ubuntu 24.04 CI устанавливает системные зависимости Chromium через `npx playwright install --with-deps chromium`. Voice stability offline отдельно использует `requirements-voice-lab.txt`; точные составы CI описаны в workflow. Browser E2E используют fake audio, не являются физической проверкой микрофона и не запускают реальную телефонию.

| Workflow | Назначение |
| --- | --- |
| [Voice stability offline](.github/workflows/voice-stability.yml) | Python offline, legacy/integration/E2E, Windows smoke/B06 и Studio F, F16 audit. Длительный D06 — отдельный opt-in, а не обязательный push-тест. |
| [Studio frontend](.github/workflows/studio-frontend.yml) | Проверка коллизий tracked-путей и имён модулей, TypeScript/Vite build, Chromium Playwright, сохранение артефактов. |

Оба workflow настроены на push в `main` и pull request в `main`. История старых веток и доказательства предыдущих проверок сохраняются. Проверяйте заключения всех обязательных jobs на конкретном SHA: зелёный статус не переносится автоматически на новый коммит.

### Подтверждённая контрольная точка (16.12.2026)

- Принятый код UAT-FIX-01/02: [`7e32115`](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/7e32115cc464eb4774f91843a9c4c81767fa5b31). [Voice stability offline 49768597387](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49768597387) и [Studio frontend 49768597333](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49768597333) — success.
- По отчёту владельца: локальный чистый Windows-стенд, npm ci/build/dev OK, Playwright 29/29 (7 мин), money 3/3, recording 49,3 с при лимите 60 с, case-collision unittest 6/6, коллизий не найдено. Результаты владельца не являются независимой сторонней приёмкой.
- Консолидация: [`bc9d501`](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/bc9d501a0c210e7f583373ba8abb244e623486ea) — fast-forward main, изменения только CI-конфигурации относительно принятого кода. Отдельные [offline CI 49788044914](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49788044914) и [frontend CI 49788044816](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49788044816) проверяются по ссылкам.

## 7. Стендовое развёртывание

Этот раздел описывает план, а не выполненный деплой. Локальная Studio проверена; удалённая защищённая публикация интерфейса, реальные разговоры и коммерческий запуск не приняты. `deploy/` содержит прежние конфигурации голосового контура, не готовый проверенный комплект удалённого Studio-деплоя.

1. Выделить независимый Linux staging с отдельным системным пользователем, БД, аудиохранилищем и сетевой изоляцией. Зафиксировать SHA.
2. Выполнить read-only диагностику, проверить владельца и права файлов, резервное копирование и восстановление по D04. Не смешивать Studio, middleware и staging state.
3. Установить проверенные версии зависимостей, собрать frontend и поднять офлайн API. Сначала проверить доступ в локальном контуре.
4. Отдельно спроектировать и испытать защищённый remote access, TLS, same-origin proxy, Host/CSRF/cookie и CSP. Не ослаблять защиту для доступа снаружи.
5. Проверить UI, сохранение данных при перезапуске, restore и ресурсы сервера на синтетике. Не активировать внешние провайдеры, исходящие кампании и CRM-записи.
6. Реальные AI, голос, тестовая телефония и CRM — только отдельными согласованными пакетами после выполнения применимых security/operator/legal gates.

Для голосового ядра: [D04 Deploy / rollback](docs/D04_DEPLOY.md), [Local Voice Lab](docs/LOCAL_VOICE_LAB.md), [FreeSWITCH duplex staging](docs/FREESWITCH_DUPLEX_STAGING.md), [Release gate](docs/VOICE_RELEASE_GATE.md). Подключение платных моделей и вызовы по тестовым номерам требуют отдельного допуска и бюджета.

### 7.1. Гибридный режим: плагины и канал

Для раздельного развёртывания добавлен плагинный слой: Voice Studio и голосовое ядро можно запускать как вместе на одном сервере, так и на разных узлах. Профили `all`, `studio`, `voice` описаны в `config/plugins.yaml`; управляющий канал — подписанный HTTP JSON RPC через SSH-туннель или частную сеть. SIP/RTP и голос к провайдеру через канал не идут.

Запуск и настройка: [Гибридный режим](docs/HYBRID_PLUGINS.md) и [порядок развёртывания](docs/HYBRID_DEPLOYMENT.md), примеры окружения — в `deploy/hybrid/`. В голосовом плагине уже есть методы `voice.call.start`, `voice.call.status` и `voice.scenario.list`, которые запускают старый v8-движок звонка; это отдельный путь и он не снимает release-gate нового middleware API. Передача сценариев Studio в звонок ещё не реализована. Наличие плагинов не считается разрешением на коммерческие звонки.

## 8. Безопасность, данные и эксплуатация

- Не помещать в Git реальные ключи, пароли, БД, номера клиентов, записи, персональные данные, файлы окружения или приватные адреса инфраструктуры.
- Использовать защищённые абсолютные пути и раздельные состояния; для POSIX приватный каталог с режимом 0700, БД и sidecar-файлы 0600. Windows-регресс не подтверждает эквивалентную ACL-защиту.
- Миграции Studio выполняются явно через операторский CLI, а не при первом HTTP-запросе. Перед изменением существующей базы предусмотреть проверенную резервную копию. Поддерживаемые операции бэкапа/восстановления сверять с D04 и профильной документацией Studio; SQLite-копия сама по себе не является полной копией аудио.
- Сохранять утверждения, версии и привязки аудио; не подменять подтверждённые результаты синтетическими успехами. Не включать live-режим для обхода release gate.
- Резервирование, лимиты и плановые стоимости в офлайн-контуре не являются фактом оплаты или разрешением звонка.

## 9. Готовность и следующие этапы

| Этап | Статус |
| --- | --- |
| F16 Engineering | ACCEPTED (scoped) |
| UAT-FIX-01 / UAT-FIX-02 | ACCEPTED владельцем, локальный регресс 29/29 |
| Ручная офлайн UAT | PARTIAL PASS; не подтверждены все 13 направлений вручную |
| F16-SEC-DEP-01b–01d | ACCEPTED; точечные обновления зависимостей |
| F16-RISK-02 / F-R12 (P1) | OPEN: 01e–01h не начаты, полный актуальный аудит зависимостей не завершён |
| F-R08 (P0) | OPEN: ротация/отзыв ранее раскрытых ключей и решение по истории — owner-action |
| UAT-UX-01 / UAT-AI-01 / UAT-VOICE-01 | NOT STARTED; требуют отдельного решения |
| Независимое ревью | NOT PERFORMED |
| F17 | BLOCKED / NOT STARTED |
| E-gate / коммерческая эксплуатация | CLOSED / NO-GO |

Обновление `main` не снимает эксплуатационные ограничения. Новые этапы начинаются после отдельного решения владельца. Планируемая последовательность: изолированный staging → реальные AI и физическое аудио → закрытие применимых рисков → контролируемые тесты телефонии и CRM → ограниченный пилот при допуске. Критерии готовности — подтверждённые измерения, а не условный процент наличия кода.

## 10. Документация

| Документ | Содержание |
| --- | --- |
| [План F01–F17](docs/F_COMMERCIAL_PLATFORM_PLAN.md) | Цели платформы и этапы развития |
| [F01: архитектура и контракты](docs/F01_ARCHITECTURE_AND_CONTRACTS.md) | Границы, контракты, риски, тестовая матрица |
| [F02: основа Studio](docs/F02_STUDIO_FOUNDATION.md) | Инициализация, авторизация и хранение |
| [F05: генерация](docs/F05_GENERATION_ACCEPTANCE.md) / [F06: знания](docs/F06_KNOWLEDGE_ACCEPTANCE.md) | Генерация, утверждение и источники |
| [F07: запись](docs/F07_RECORDING_ACCEPTANCE.md) / [F08: аудио](docs/F08_RECORDING_ACCEPTANCE.md) | Запись, подготовка и приватное хранение |
| [F09: runtime](docs/F09_RUNTIME_ACCEPTANCE.md) / [F10: симуляция](docs/F10_SIMULATION_ACCEPTANCE.md) | Офлайн маршрутизация и воспроизведение |
| [F11](docs/F11_ACCEPTANCE.md), [F12](docs/F12_ACCEPTANCE.md), [F13](docs/F13_ACCEPTANCE.md), [F14](docs/F14_ACCEPTANCE.md), [F15](docs/F15_ACCEPTANCE.md) | Кампании, эксперименты, опыт, предложения, CRM и финансы |
| [F16: аудит и приёмка](docs/F16_AUDIT_AND_ACCEPTANCE.md) | История инженерной приёмки, доказательства, остаточные риски |
| [D04: развёртывание](docs/D04_DEPLOY.md) / [E: operator runbook](docs/E_OPERATOR_RUNBOOK.md) | Диагностика, восстановление, подготовка стендового допуска |
| [Release gate](docs/VOICE_RELEASE_GATE.md) / [Voice roadmap](docs/VOICE_PRODUCTION_ROADMAP.md) | Требования до реальных звонков и коммерческого запуска |
| [Гибридные плагины](docs/HYBRID_PLUGINS.md) | Плагины, профили, подписанный канал, туннели и границы развёртывания |
| [Гибридное развёртывание](docs/HYBRID_DEPLOYMENT.md) | Пошаговый запуск Studio и voice на двух узлах, unit-примеры и проверка |

Документы отдельных этапов сохраняют исторические статусы и ссылки на прежние ветки; их не следует интерпретировать как новый допуск. Состояние актуального коммита и CI проверяется в GitHub.

---

Проект ООО «Про Климат». README — техническая точка входа; не заменяет эксплуатационные процедуры и решение владельца о выпуске.
