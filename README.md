# Pro Climate Dialer 📞

AI-автообзвонщик для ООО «Про Климат» — автоматические звонки клиентам с предложением климатического оборудования.

## Архитектура

```
Caller → SIP (Telphin) → FreeSWITCH → ESL → AI Agent (Python)
                                              ↕
                                      Yandex Realtime API
                                    (STT + YandexGPT + TTS)
```

## Версии

| Версия | Файл | STT | LLM | TTS | Латентность |
|--------|------|-----|-----|-----|-------------|
| v1 | `fs_ai_agent.py` | Yandex HTTP | OpenRouter | Yandex HTTP | ~6-8s |
| v2 | `fs_ai_agent_v2.py` | Yandex gRPC | OpenRouter | Yandex gRPC | ~4-5s |
| v3 | `fs_ai_agent_v3.py` | Yandex gRPC | OpenRouter | Yandex gRPC | ~4-5s |
| v4 | `ari_agent_v4.py` | Yandex gRPC + Vosk | OpenRouter | Yandex gRPC | ~4s |
| v5 | `fs_ai_agent_v5.py` | Yandex streaming gRPC | OpenRouter | Yandex gRPC | ❌ INVALID_ARGUMENT |
| v6 | `fs_ai_agent_v6.py` | Yandex file gRPC | OpenRouter | Yandex gRPC v3 | ~12-15s/turn |
| **v7** | `fs_ai_agent_v7.py` | **Yandex Realtime API** | **YandexGPT** | **Realtime API** | **~0.5-0.8s** |

## v7 — Yandex Realtime API (текущая)

Единый WebSocket-пайплайн: STT + YandexGPT + TTS + серверный VAD в одном соединении.

### Ключевые преимущества v7:
- **Латентность ~0.5-0.8s** вместо ~4.3s в v6
- Серверный VAD (не нужен webrtcvad на клиенте)
- Встроенный barge-in (клиент перебивает — бот замолкает)
- Стриминг аудио в обоих направлениях (без файлового I/O для STT/TTS)
- Одна WebSocket-связь вместо трёх отдельных API

### Персонаж

**Евгения (Женя)** — девушка-менеджер из ООО «Про Климат». Звонит клиентам предложить климатическое оборудование.

- Голос: `jane` (cheerful) — молодой, дружелюбный женский голос
- Стиль: тёплая, краткая, 8-12 слов за фразу
- Серверный VAD: threshold=0.6, silence=600ms

## Установка и запуск

### Требования

- Linux-сервер (Ubuntu/Debian)
- FreeSWITCH с ESL (порт 8021)
- SIP-транк (Telphin)
- Python 3.10+
- Yandex Cloud аккаунт с доступом к Realtime API

### 1. Установка FreeSWITCH

```bash
# Установите FreeSWITCH (пример для Debian/Ubuntu)
apt-get update && apt-get install -y freeswitch freeswitch-mod-esl freeswitch-mod-sofia
```

### 2. Настройка SIP-транка (Telphin)

В `/etc/freeswitch/sip_profiles/external/telphin.xml`:

```xml
<include>
  <gateway name="telphin">
    <param name="username" value="ВАШ_SIP_ЛОГИН"/>
    <param name="password" value="ВАШ_SIP_ПАРОЛЬ"/>
    <param name="proxy" value="sip.telphin.com:5060"/>
    <param name="register" value="true"/>
  </gateway>
</include>
```

### 3. Установка Python-зависимостей

```bash
cd /opt/ai-caller
python3 -m venv .
source bin/activate
pip install aiohttp webrtcvad grpcio protobuf python-dotenv

# Yandex Cloud SDK для gRPC STT/TTS
pip install yandex-cloud-ml-sdk
```

### 4. Настройка переменных окружения

Создайте `/opt/ai-caller/.env`:

```env
# Yandex Cloud (Realtime API)
YC_REALTIME_API_KEY=your_yandex_api_key
YC_REALTIME_FOLDER_ID=your_folder_id

# Для v6 (fallback)
YC_API_KEY=your_yandex_api_key
YC_FOLDER_ID=your_folder_id

# OpenRouter (для v6)
OPENROUTER_API_KEY=your_openrouter_key

# Тестовый номер
TARGET_PHONE=+7XXXXXXXXXX
```

### 5. Настройка systemd-сервиса

Создайте `/etc/systemd/system/fs-ai-agent.service`:

```ini
[Unit]
Description=FreeSWITCH AI Agent v7 (Yandex Realtime API)
After=freeswitch.service

[Service]
Type=simple
WorkingDirectory=/opt/ai-caller
ExecStart=/opt/ai-caller/bin/python3 /opt/ai-caller/fs_ai_agent_v7.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
systemctl daemon-reload
systemctl enable fs-ai-agent
systemctl start fs-ai-agent
```

### 6. Запуск тестового звонка

```bash
/opt/ai-caller/bin/python3 /opt/ai-caller/fs_ai_agent_v7.py --call
```

## Структура проекта

```
/opt/ai-caller/
├── fs_ai_agent_v7.py       # v7 — Yandex Realtime API (текущая)
├── fs_ai_agent_v6.py       # v6 — file-based gRPC (fallback)
├── fs_ai_agent_v5.py       # v5 — streaming STT (не работает)
├── fs_ai_agent_v4.py       # v4 — ARI + Vosk fallback
├── fs_ai_agent_v3.py       # v3 — gRPC STT/TTS
├── fs_ai_agent_v2.py       # v2 — gRPC STT/TTS
├── fs_ai_agent.py          # v1 — HTTP STT/TTS
├── yandex_speechkit.py     # Модуль Yandex SpeechKit (HTTP + gRPC)
├── .env                    # Переменные окружения
├── bin/                    # Python venv
└── lib/                    # Python venv
```

## Yandex Realtime API

v7 использует Yandex Realtime API — единый WebSocket-пайплайн:

- **URL**: `wss://ai.api.cloud.yandex.net/v1/realtime?model=gpt://<FOLDER_ID>/speech-realtime-250923`
- **Аутентификация**: `Authorization: Api-Key <API_KEY>`
- **Аудио**: PCM 16-bit LE, 8000 Hz (для телефонии)
- **Протокол**: совместим с OpenAI Realtime API
- **Доступные голоса**: alena, dasha, jane, oksana, omazh, zahar, ermil, filipp
- **Стоимость**: ~7₽ за 60-секундный звонок

### События протокола

| Событие | Направление | Описание |
|---------|-------------|----------|
| `session.update` | Клиент → Сервер | Настройка сессии (промпт, аудио, VAD) |
| `input_audio_buffer.append` | Клиент → Сервер | Отправка аудио (base64 PCM) |
| `response.create` | Клиент → Сервер | Запрос генерации ответа |
| `input_audio_buffer.speech_started` | Сервер → Клиент | Клиент начал говорить (barge-in) |
| `input_audio_buffer.speech_stopped` | Сервер → Клиент | Клиент замолчал |
| `conversation.item.input_audio_transcription.completed` | Сервер → Клиент | Распознанный текст |
| `response.output_audio.delta` | Сервер → Клиент | Чанк аудио ответа (base64 PCM) |
| `response.done` | Сервер → Клиент | Ответ завершён |

## Логирование

```bash
# Просмотр логов
tail -f /var/log/fs-ai-agent.log

# Статус сервиса
systemctl status fs-ai-agent
```

## Roadmap

- [ ] Предзаписанные приветствия и прощания (несколько вариантов интонации)
- [ ] Сценарии диалога (ветвление в зависимости от ответов)
- [ ] Слова-заполнители (ну, эм, вот) для естественности
- [ ] Интеграция с CRM
- [ ] Дашборд статистики звонков
- [ ] Автодозвон по расписанию

## Лицензия

Приватный проект ООО «Про Климат»
