# D01 — один контролируемый smoke: инструкция оператора

Только изолированный POSIX-стенд FreeSWITCH, один внутренний разрешённый номер, локальные STT/LLM/TTS. D01 — офлайн-проверка; **реальный звонок допускается только после отдельного разрешения E01**. Production media gate, очередь, автоматические повторы и коммерческая квалификация не включаются.

## 1. Заполнить конфигурацию стенда

В приватном каталоге (0700) подготовить существующую SQLite staging DB, отдельный каталог WAV (0700), установленный набор моделей и действующий тариф C03. Секреты передавать через защищённое окружение, не в командной строке/отчёте. Переменные ниже — обозначения, не готовые учётные данные:

- `ESL_PASSWORD`, `STAGING_INTERNAL_PHONE`, `CALLER_ID`, `SIP_GATEWAY`, `ESL_PORT` (при необходимости; ESL только `127.0.0.1`).
- `STATE`, `RECORD_DIR`, `TONE_DIR`, `LLM_MODEL`, `TTS_MODEL`, `PERIOD`, `REVISION`, `RESERVE_RUB` — реальные пути и операторский лимит. При первом запуске БД и бюджет создаются явно через `python -m scripts.staging_duplex_call --init-state --state "$STATE"` и `python -m scripts.staging_voice_budget --state "$STATE" configure --period "$PERIOD" --limit-rub "$LIMIT_RUB"`; тариф регистрируется `python -m scripts.staging_voice_budget --state "$STATE" register-tariff --file "$TARIFF_JSON"`. Не повторять configure для существующего периода.
- В тарифе должны быть все фактически оплачиваемые meters, в том числе `telephony` с unit `ms` и явной политикой округления. Состав и цены берутся из договоров, не из тестовых fixtures. До звонка проверить действующую ревизию, наличие резерва и отсутствие unresolved session.
- Для опциональной CRM-части создать вручную отдельную открытую тестовую сделку с названием, начинающимся с `[DIALER TEST] `, и ровно одним связанным контактом с внутренним разрешённым номером. Указать `STAGING_SMOKE_CRM_PORTAL` и `STAGING_SMOKE_CRM_DEAL_ID` в операторском окружении; авторизация Bitrix24 должна относиться к тому же порталу. Без всех CRM-параметров и подтверждения комментарий не отправляется. Обычная сделка, другой контакт, портал или ID не допускаются.

## 2. Подтвердить разрешение

Оператор отдельно подтверждает внутренний номер, коммерческую лицензию `mod_audio_stream`, разрешение на запись обоих участников и, при включении CRM, только указанную тестовую сделку. Сверить наличие локальных моделей, условия тарифа, бюджет и свободный слот. Установить `umask 077`. Выбрать **новый** путь `ARTIFACT` для UUID и отдельный `REPORT` для JSON; не использовать существующий артефакт повторно. Для D01 до разрешения E01 выполнять только офлайн-тесты:

```bash
python -m pytest -q tests/integration/test_staging_smoke.py tests/integration/test_d01_smoke.py
```

## 3. Запустить один smoke и сверить результат

Только после допуска E01 оператор запускает команду (не скрипт автоматически):

```bash
python -m scripts.staging_smoke --state "$STATE" --call "$STAGING_INTERNAL_PHONE" \
  --caller-id "$CALLER_ID" --gateway "$SIP_GATEWAY" --esl-port "${ESL_PORT:-8021}" \
  --tone-dir "$TONE_DIR" --llm-model "$LLM_MODEL" --tts-model "$TTS_MODEL" \
  --record-dir "$RECORD_DIR" --session-artifact "$ARTIFACT" --output-report "$REPORT" \
  --budget-period "$PERIOD" --tariff-revision "$REVISION" --reserve-rub "$RESERVE_RUB" \
  --confirm-internal-test --confirm-commercial-module --confirm-recording \
  --crm-portal "$STAGING_SMOKE_CRM_PORTAL" --crm-deal-id "$STAGING_SMOKE_CRM_DEAL_ID" \
  --confirm-test-crm
```

Без CRM убрать `--crm-portal`, `--crm-deal-id`, `--confirm-test-crm`, сохранив `--output-report "$REPORT"`. Не перенаправлять stdout в тот же файл: оболочка создаёт/обнуляет его до запуска, а CLI требует новый приватный путь и отказывается перезаписывать его. Скрипт выполняет не более одного originate; не создавать другой звонок после ошибки без ручной сверки. Код выхода 0 означает завершение сценария, не сертификацию акустики; 2 — ошибка, JSON всё равно имеет девять полей: `ttfa_p50_ms`, `ttfa_max_ms`, `turns`, `barge_in`, `termination_cause`, `duration_s`, `cost_per_minute_rub`, `recording_path`, `bitrix24_status`. Неизвестные значения — null/unconfirmed. UUID сохраняется до originate в отдельном служебном JSON, без номера, токенов или транскрипта. Отчёт не включает номер/имя/текст разговора; путь WAV и сам артефакт остаются внутренними данными, не публикуются.

Первичный отчёт обычно содержит `cost_per_minute_rub: null`: elapsed time, резерв, расчётная цена и legacy settlement не подтверждают начисления. После получения CDR и всех начислений оператор сопоставляет их с UUID из `ARTIFACT` и готовит файл по схеме C03 (`duration_ms`, `meters`, `evidence`), включая `telephony/ms`, идентификатор CDR и фактическую сумму в целых микрорублях. Запустить **без повторного звонка**:

```bash
SESSION_UUID=$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["session_uuid"])' "$ARTIFACT")
python -m scripts.staging_voice_budget --state "$STATE" reconcile --session "$SESSION_UUID" --file "$CDR_JSON"
python -m scripts.staging_smoke_review --state "$STATE" --session-artifact "$ARTIFACT" \
  --report-file "$REPORT" --output-report "$RECONCILED_REPORT"
```

Отдельный новый путь `RECONCILED_REPORT` сохраняет исходные измерения; не перенаправлять stdout в этот файл. Цена за минуту считается только из подтверждённого C03 `confirmed_micro`, совпадающего с `settled_micro`, и положительной CDR-длительности; итог округляется half-up до 6 знаков только для отображения. Подтверждённый нулевой расход допустим при положительной CDR-длительности. Неполные данные сохраняют hold; нулевая/неизвестная длительность не даёт цену за минуту. Не использовать legacy `settle --final-rub` как доказательство CDR.

Если CRM `unconfirmed` после отправки, **не повторять comment.add**. Оператор находит известный ID комментария по UUID в разрешённой тестовой сделке. Команда `staging_smoke_review` с дополнительными `--crm-portal "$STAGING_SMOKE_CRM_PORTAL" --crm-deal-id "$STAGING_SMOKE_CRM_DEAL_ID" --confirm-test-crm --crm-comment-id "$COMMENT_ID"` выполняет только readback и локальное подтверждение при точном совпадении ID, сделки и текста. Если ID неизвестен или совпадение не доказано, оставить `unconfirmed` и передать на сверку. При неизвестном состоянии звонка сохранять резерв и слот, не редактировать SQLite вручную и не делать повторный originate. A02 HTTP-реконсиляция освобождает только middleware `outbound_session`, а не независимый staging `voice_reservation`. Для staging проверить `python -m scripts.staging_duplex_call --status --state "$STATE"`; при unresolved остановить серию и эскалировать на отдельную сверку, не обещая автоматическое освобождение.

### Граница офлайн-подтверждения

`test_d01_smoke.py` запускает настоящий `staging_smoke.run` → `staging_duplex_call.run` → `LegacyESLClient` → `run_one_call` → `MediaBridge` → `duplex_conversation` с TCP fake ESL, реальным loopback WS PCM, локальными HTTP NDJSON/PCM и CRM-ответами, реальными адаптерами STT/LLM/TTS, WAV и SQLite. Подменены внешние FreeSWITCH/модели/Bitrix24, нативная STT inference и инвентаризация установленного GPU/моделей; POSIX использует настоящий FIFO на стороне эмулируемого FreeSWITCH. Windows использует WS и реальные WAV-байты с тестовой подменой только POSIX-прав и без FIFO; live smoke на Windows остаётся запрещённым. Успех, несоответствующий CRM-readback, обычная сделка и отказ originate проверяются отдельно. Outbox smoke изолирован от коммерческого middleware outbox C01 и qualification-потока. Реальная телефония, слышимость, лицензия, биллинг и доступ к Bitrix24 не проверяются этим тестом; это остаётся задачей оператора E01.
