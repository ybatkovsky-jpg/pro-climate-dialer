# P0.2 — стендовый дуплекс FreeSWITCH

Кандидат: коммерческий mod_audio_stream 1.1.0, документированный протокол:
https://modrealtime.ai/docs/mod-audio-stream
Community Edition не следует считать эквивалентной: проверять редакцию, совместимость,
стоимость, условия лицензии и доступность до установки. Не менять существующий FreeSWITCH.

## Что интегрировано

- core/freeswitch_media.py: loopback WebSocket на один UUID и одноразовый токен,
  PCM16 LE mono 8 кГц, 20 мс, bounded входная очередь, pacing исходящих кадров;
  STREAM_NO_RECONNECT=true; break и stop через ESL с проверкой ответа.
- core/duplex_conversation.py: входящие фреймы читаются и во время речи бота;
  энергетический VAD, pre-roll, ограниченные очереди, потоковое STT→LLM→TTS,
  отмена ответа перед следующим распознаванием. Без бизнес-инструментов.
- scripts/staging_duplex_call.py: существующее durable UUID reservation,
  проверка наличия модуля до originate, один явно разрешённый тестовый номер.
  probe (тон + короткое эхо) и local (голосовые модели).
- Не используется WAV или uuid_broadcast для нового медиамаршрута.

## Предпосылки

Изолированный Linux FreeSWITCH, совместимый лицензированный модуль, разрешённый
внутренний номер и SIP gateway. Модуль должен быть загружен оператором, отдельно.
Проверить локально: fs_cli -x 'version', fs_cli -x 'module_exists mod_audio_stream'.
Обе команды только чтение; наличие модуля не гарантирует двусторонность.
Использовать отдельное окружение, не production, установить зависимости из
requirements-voice-lab.txt. ESL_PASSWORD передать безопасно из локального
окружения, не в аргументах, логах или Git. Не открывать ESL или WS публично.

Первый запуск только probe:

    python -m scripts.staging_duplex_call --init-state --state /private/duplex.sqlite
    python -m scripts.staging_duplex_call --status --state /private/duplex.sqlite
    python -m scripts.staging_duplex_call --call AUTHORIZED_INTERNAL_NUMBER --state /private/duplex.sqlite --caller-id AUTHORIZED_CID --gateway TEST_GATEWAY --confirm-internal-test --confirm-commercial-module --mode probe

Это реальный вызов, потенциально платный: запускать только после явного разрешения.
Слушатель должен услышать короткий тон 440 Гц и эхо собственной речи (наушники).
Сверить CDR и UUID, затем проверить terminal status. При ошибке не повторять
набор, не удалять SQLite. Нет автоматического повторного набора.
Если модуль не установлен или команду отвергает, остановиться.

После подтверждения звука в обе стороны можно заменить probe на local и добавить
--tone-dir PATH --llm-model EXACT_LOCAL_MODEL --tts-model EXACT_LOCAL_TTS --voice VOICE.
Провайдеры должны быть запущены на том же хосте, что и агент. Текущий мост и HTTP
адаптеры ограничены loopback. Для FreeSWITCH на VPS и RTX 3090 в офисе нужен
отдельный защищённый медиаканал (приватная сеть/WSS + аутентификация, контроль
джиттера и задержек), не выставлять Ollama в Интернет. Вариант на одном локальном
Linux/WSL стенде возможен только при проверенной совместимости всех компонентов.

## Неподтверждённое

- Подлинный mod_audio_stream, его лицензия, фактическое наличие на рабочем FS,
  реальные PCM/byte order, форма событий и обработка channel variables.
- WS отправка и принятие break не подтверждают слышимый звук и акустический
  flush; возможен хвост в TCP/медиабуфере. Измерять реальным loopback/записью.
- VAD/перебивание, качество голоса, задержка, VRAM, коммерческие сценарии.
- Профиль local пока не связывает историю между репликами, не использует цены,
  CRM, переводы, бюджетные лимиты или speech-to-speech API.
- Старый v8 остаётся отдельным baseline, middleware outbound gate не снят.
- Не разворачивать этот стенд на действующей телефонии без согласования.
