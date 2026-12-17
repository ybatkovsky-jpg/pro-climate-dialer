# Гибридное развёртывание: рабочий порядок

Это пошаговый рецепт для пары узлов: Studio на одном сервере, голосовой
плагин на другом. Пример не содержит адресов, ключей и телефонных номеров;
значения берите из своей инфраструктуры. Соединение узлов — только личный
SSH-туннель или VPN, не публичный HTTP.

Проверенный результат такого развёртывания:

- Studio API и Vite-интерфейс слушают loopback;
- голосовой плагин видит FreeSWITCH и Telphin SIP;
- подписанный канал отвечает на `ping` через SSH-туннель;
- голосовой плагин запускает старый v8-движок, и тестовый звонок проходит
  до разговора с Yandex Realtime.

## 1. Подготовка репозиториев

На обоих узлах:

```bash
git fetch origin feat/hybrid-plugins
git checkout -B feat/hybrid-plugins origin/feat/hybrid-plugins
```

На Studio-узле:

```bash
cd /opt/pcl-hybrid
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

mkdir -p private
chmod 700 private
```

На голосовом узле зависимости ставятся в его существующий venv (пример
раскладки — `/opt/ai-caller`). Обязательно проверьте, что FreeSWITCH слушает
ESL на loopback, а шлюз Telphin находится в состоянии `REGED`.

## 2. Studio-узел

1. Скопируйте `deploy/hybrid/studio.env.example` в `.env`, сгенерируйте
   `PCL_CHANNEL_SECRET` (`openssl rand -hex 32`) и используйте **тот же**
   секрет на голосовом узле.
2. Задайте абсолютные пути `STUDIO_DB_PATH`,
   `STUDIO_STAGING_STATE_PATH`/`STATE` и `DB_PATH`. Их родительские каталоги
   должны иметь режим `0700`; файлы создаются с режимом `0600`.
3. Инициализируйте базу явной командой:

```bash
cd /opt/pcl-hybrid
set -a; . ./.env; set +a
.venv/bin/python -m voice_studio.operator initialize
```

4. Создайте владельца:

```bash
.venv/bin/python -m voice_studio.operator bootstrap-admin \
  --organization "Про Климат" --login studio-owner
```

Команда запросит пароль интерактивно; пароль не сохраняется в аргументах.
Если оператор создаёт пользователя неинтерактивно, он должен использовать
функцию `voice_studio.operator.bootstrap` и сам обеспечить хранение пароля
вне Git.

5. Соберите/проверьте frontend:

```bash
cd frontend/voice-studio
PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci
npm run build
```

6. Установите unit-файлы из `deploy/hybrid/*.service.example` (уберите
   суффикс `.example`), проверьте пути и запустите
   `proclimate-studio.service` и `proclimate-studio-ui.service`.
7. Настройте SSH-доступ Studio→Voice по ключу и установите
   `pcl-voice-tunnel.service`. В примере туннель поднимает локальный порт
   `28000` на голосовой `127.0.0.1:8000`; если порт занят, выберите свободный
   и отразите его в `PCL_PEERS` (`{"voice":"http://127.0.0.1:28000"}`).

## 3. Голосовой узел

Для старого v8-пути в `.env` нужны:

- `PCL_NODE_ID`, общий `PCL_CHANNEL_SECRET`, разрешённые узлы и `PCL_PEERS`;
- `PCL_VOICE_ALLOW_LEGACY_CALLS=1` — явное разрешение на старый путь;
- `PCL_VOICE_ALLOWED_PHONES` — нормализованные цифры через запятую; без
  allowlist лучше не включать;
- `PCL_VOICE_LEGACY_STATE` в приватном каталоге `0700`;
- `CALLER_ID`, `ESL_PASSWORD`, `YC_REALTIME_API_KEY`/`YC_REALTIME_FOLDER_ID`,
  TTS-ключи `YC_API_KEY`/`YC_FOLDER_ID`, `SIP_PROFILE`;
- `YANDEX_REALTIME_MODEL` — по умолчанию
  `speech-realtime-max-tts-live` (старые `speech-realtime-250923` и
  `speech-realtime-260528` могут вернуть `model_access_denied`);
- `DIALER_BUDGET_PERIOD`, `DIALER_TARIFF_REVISION`, `DIALER_RESERVE_RUB`.

Пароль ESL в `.env` должен совпадать с
`/opt/freeswitch/conf/autoload_configs/event_socket.conf.xml`. Проверьте
`validate_middleware_startup()` и что `sofia status` показывает Telphin
`REGED`.

Один раз настройте период бюджета в отдельном SQLite старого агента:

```bash
PYTHONPATH=/opt/ai-caller /opt/ai-caller/venv/bin/python \
  scripts/staging_voice_budget.py --state "$PCL_VOICE_LEGACY_STATE" \
  configure --period "$DIALER_BUDGET_PERIOD" --limit-rub 5000
```

Старый агент допускает один звонок за раз и хранит резервирование в своём
state-файле. Состояние `voice.call.status` живёт в памяти voice-плагина;
после перезапуска процесса история заданий пропадает.

Перед запуском нового сервиса остановите прежние юниты, которые занимают
`8000` или держат ESL (`ai-caller`, `fs-ai-agent`, `fs-ai-middleware`).
Затем установите unit из `deploy/hybrid/proclimate-voice.service.example` и
запустите его.

## 4. Проверка

С любого узла с доступом к Studio API:

```bash
cd /opt/pcl-hybrid
set -a; . ./.env; set +a
.venv/bin/python -m plugin_runtime rpc \
  --peer voice --plugin voice --method ping
.venv/bin/python -m plugin_runtime rpc \
  --peer voice --plugin voice --method voice.scenario.list
```

Первый вызов должен вернуть `{"pong": true, ...}`. Проверка звонка:

```bash
.venv/bin/python -m plugin_runtime rpc \
  --peer voice --plugin voice --method voice.call.start \
  --params '{"phone":"+70000000000","scenario":"cold_call"}'
```

Номер в команде — синтетический пример. Для реального теста подставьте номер,
который есть в `PCL_VOICE_ALLOWED_PHONES`, и заранее убедитесь, что бюджет
периода настроен. Затем опрашивайте `voice.call.status` с полученным
`call_id`.

## 5. Доступ к Studio

Публиковать Vite-сервер и Studio API в интернете не следует: обе службы
привязаны к loopback и рассчитаны на туннель. Оператор может поднять
SSH-порт-форвард до Studio-узла, например через промежуточный хост:

```bash
ssh -J root@<studio-ssh-host> root@<studio-host> \
  -N -L 5173:127.0.0.1:5173
```

После этого интерфейс открывается на `http://localhost:5173/`; Vite сам
проксирует `/studio/api/v1` на локальный Studio API. Для входа используйте
созданного владельца. Пароль, созданный неинтерактивным bootstrap, храните
только на Studio-узле с правами `0600` и не переносите в репозиторий.

## 6. Что ещё не входит

Сценарии нового Studio (граф с записанными репликами) пока не управляют
старым v8-движком (YAML-FSM + Yandex Realtime). Это отдельный слой
совместимости/рантайма. Текущий гибрид даёт работающий управляющий канал и
звонки через старый движок; перенос сценарного рантайма — следующий этап.
