# E-этап — RUNBOOK оператора (E01–E03, реальный стенд)

Единая процедура E-этапа. Реальные звонки — только оператор после
отдельного решения владельца. D06 подтверждает офлайн-инварианты,
но не заменяет живую телефонию, акустику, CDR и 8-часовой soak.

## 0. Входные гейты

- Ветка dev/voice-stability, четыре обязательных CI job success.
  Long job запускается только по opt-in. Из полного клона с
  авторизованным gh выполнить `python -m scripts.d05_audit --check-ci --json`:
  исторический A–D реестр 23/23, ok=true. D06 long evidence —
  отдельный завершённый CI, не текущий run.
- Прочитать OFFLINE_EXECUTION_PLAN.md, D01_SMOKE_OPERATOR.md,
  D04_DEPLOY.md, D02_SECURITY.md, A04_ROUTE_AND_SECRET_AUDIT.md.
- GET /api/health и /api/ready возвращают outbound_ready=false,
  blocker media_route_not_verified. `require_verified_media_route()`
  безусловно возвращает 503: ни E01 на отдельном staging-маршруте,
  ни env-флаг не снимают гейт. Middleware потребует отдельно принятого
  конкретного media adapter. Не включать legacy agents параллельно.

## 1. Доступы и ресурсы

- Изолированный Linux-стенд: отдельные private SQLite middleware/staging,
  каталог записей 0700, файлы 0600; Python≥3.12.
- FreeSWITCH с согласованным коммерческим mod_audio_stream 1.1.0,
  mono PCM16 LE 8 kHz, 20 мс. Версию/лицензию и реальный формат
  проверяет оператор; код проверяет module_exists и флаг согласия,
  не сертификат лицензии.
- Разрешённый внутренний номер Telphin, caller ID, тестовый gateway,
  один согласованный номер E01. Не набирать неразрешённые номера.
- Тестовый Bitrix24 портал и открытая тестовая сделка [DIALER TEST]
  с ровно одним согласованным контактом, согласно D01.
- E01 по D01 использует local/free STT/LLM/TTS (Tone/Ollama/TTS),
  без каталога и очереди. Yandex API key требуется middleware preflight;
  это не означает обращение локального smoke к Yandex.
  Облачные профили — отдельные согласованные испытания.
- Доступ к CDR/биллингу Telphin и всем применимым provider charges.

## 2. Переменные окружения и аргументы

```text
API_KEY=<уникальный стендовый секрет>
ESL_PASSWORD=<не ClueCon, уникальный>
YANDEX_API_KEY=<стендовый ключ для middleware preflight>
ESL_HOST=127.0.0.1
ESL_PORT=8021
CALLER_ID=<разрешённый caller ID>
SIP_GATEWAY=<имя тестового FreeSWITCH gateway для staging>
DB_PATH=<приватный каталог>/middleware.sqlite
RECORD_DIR=<приватный каталог WAV>
MAX_CONCURRENT_CALLS=1
CALLING_HOURS_START=9
CALLING_HOURS_END=20
CALLING_TZ=Asia/Vladivostok
CALL_INTERVAL_S=30
MAX_RETRY_ATTEMPTS=3
STAGING_INTERNAL_PHONE=<разрешённый номер E01>
STAGING_SMOKE_CRM_PORTAL=<тестовый портал>
STAGING_SMOKE_CRM_DEAL_ID=<тестовая сделка>
```

Шаблон, не готовые учётные данные. Экспортировать только согласованные
значения, не выводить секреты. Middleware читает DB_PATH; D01 принимает
отдельный `--state "$STATE"` (staging SQLite, **не DB_PATH**).
STATE, TONE_DIR, LLM_MODEL, TTS_MODEL, PERIOD, REVISION, RESERVE_RUB,
LIMIT_RUB, TARIFF_JSON, ARTIFACT, REPORT, CDR_JSON, RECONCILED_REPORT,
BACKUP — shell-переменные для аргументов, не все автоматически читаются
из окружения. CALLING_HOURS_START/END/TZ относятся к middleware-очереди,
не к автоматическому запуску staging_smoke. Окно и номер проверять вручную.

Перед стартом middleware, на существующей и инициализированной БД:

```bash
python -m core.deploy_checks --state "$DB_PATH" --record-dir "$RECORD_DIR" --min-disk-mb 256
python -m scripts.deploy_diagnostics --state "$DB_PATH" --record-dir "$RECORD_DIR"
```

Оба отчёта должны быть ok=true. Preflight: Python≥3.12, required secrets,
numeric loopback, приватность БД/sidecars и каталога, integrity/base schema,
свободный диск≥256 МиБ, MAX_CONCURRENT_CALLS=1. Diagnostics — наличие
секретов, существование БД, целостность/таблицы; не P0-сканер и не
подтверждение реального подключения. Для staging отдельно инициализация
и версия тарифа по D01:

```bash
python -m scripts.staging_duplex_call --status --state "$STATE"
python -m scripts.staging_voice_budget --state "$STATE" summary --period "$PERIOD"
python -m scripts.local_voice_preflight --tone-dir "$TONE_DIR" --llm-model "$LLM_MODEL" --tts-model "$TTS_MODEL"
```

Ожидается reserved_session=none, доступный положительный бюджет и
действующая ревизия. local_voice_preflight требует реальных установленных
моделей/сервисов; до подготовки хоста только проверка CLI help и
синтетический тест оркестрации.

## 3. Ротация секретов

По A04_ROUTE_AND_SECRET_AUDIT.md и D02_SECURITY.md: LLM RouterAI,
Yandex, ARI/AMI, Novofon SIP, ESL, API_KEY. Ранее опубликованные ключи
считать скомпрометированными, заменить оператором. Повторить preflight
и diagnostics; секреты не публиковать.

## 4. Telphin и CDR

Подтвердить разрешённый аккаунт/номер, тариф (версия/период/цены/округление)
и резерв. Подготовить CDR и остальные начисления, привязанные к UUID;
стоимость до сверки null, не 0. Проверить безопасную остановку допуска.
Публичной команды «pause circuit» нет: внешний запрет обоих хранилищ —
rollback_guard pause. API resume остаётся 503 при закрытом media gate
и не удаляет внешние маркеры. Не открывать gate в E01.

## 5. Мониторинг и аварийная остановка

GET /api/health и /api/ready — локальная готовность, не разрешение outbound.
GET /api/queue с X-API-Key (свойство call_queue.stats, paused/circuit/alerts),
GET /api/call/reconciliation с X-API-Key. Контролировать один активный
слот, задачи/соединения, provider errors, память, CRM и запись.

При аварии прекратить новые задания, установить внешний pause по разделу
10, оставить управляющий контур для сверки. A02: POST
/api/call/reconcile/{uuid} с X-API-Key только при отсутствии локального
handler и после исключения возможности старого originate; 200 confirmed absent, 409
slot retained/conflict, 503 unavailable. A02 действует только на
middleware outbound_session. Для staging отдельно --status --state
"$STATE"; A02 не освобождает voice_reservation. При unknown сохранять
slot/hold, не править SQLite и не перенабирать; эскалировать на сверку.
Фиксировать UUID/время/причину/решение.

## 6. E01 — один авторизованный smoke

1. Один согласованный номер, все флаги, отдельная тестовая CRM по D01,
   действующая лицензия, бюджет/тариф, согласие на запись.
2. Выполнить точную команду python -m scripts.staging_smoke из
   D01_SMOKE_OPERATOR.md с --output-report "$REPORT" и
   --session-artifact "$ARTIFACT"; оба пути новые. Не перенаправлять
   stdout в тот же файл: оболочка создаёт его раньше CLI. Код 0/2 и
   девять полей JSON на stdout; сбой записи файла считается ошибкой.
3. Подтвердить фактическое двустороннее аудио, turns, barge_in,
   termination_cause, приватный WAV, реальный CRM статус и CDR после
   сверки. D01 smoke отправляет комментарий; отдельная проверка
   Bitrix24 Disk upload/link в разрешённой сделке остаётся E-задачей.
4. Отдельно проверить разрешённые контролируемые отказ/обрыв/ошибку
   провайдера. При подтверждённом терминале слот освобождён, при
   неизвестном исходе остаётся занят, новый originate запрещён.
5. Зафиксировать SHA/CI и результат; только после принятого E01 — E02.

## 7. E02 — 5 → 25 → 100

Ступенчато, решение о каждой следующей ступени принимает оператор.
Отдельные авторизованные звонки, один активный. Автоматический live
runner и увеличение параллельности не входят в D06.

Цели: P95 слышимого ответа ≤1500 мс, barge-in ≤250 мс, ноль
необъяснённых дублей/обрывов, сверка CDR и CRM, ресурсы без накопительного
роста. Девятиполевой smoke содержит TTFA p50/max и счётчик barge_in,
не слышимый P95 или latency перебивания. Оператор измеряет конец
реплики→слышимый ответ и начало перебивания→прекращение звука,
агрегирует сырые замеры; D06 офлайн-цикл не равен слышимому SLA.
Для каждого вызова также длительность, причина, WAV, CRM, стоимость,
слот и ресурсные метрики. Любой необъяснённый сбой — остановка и разбор.

## 8. E03 — восьмичасовой soak

8h реального Linux-стенда: CPU/RSS/FD/tasks/slots, p50/p95/p99 задержек,
provider/circuit/recording/CRM alerts, перезапуск, реконсиляция и
восстановление без дубля. A02 для middleware, staging — отдельная
сверка с сохранённым durable hold. Отдельно проверить rollback по D04
обоих хранилищ. Принимаются отсутствие зависаний/накопительных утечек,
подтверждённое завершение или безопасно удержанный unknown,
сходимость CRM/CDR. Пилот только отдельным письменным решением
владельца (согласия, правовые требования, бюджет, лимиты).

## 9. Критерии принятия

E01: полный отчёт, реальное аудио, CRM и CDR, нет дублей.
E02: 5/25/100 с указанными порогами, сверка каждого звонка.
E03: 8h без необъяснённой деградации/утечек, restart/rollback/alerts.
Новые дефекты исправлять офлайн с регрессиями и зелёным CI. Ни одна
офлайн-проверка не заменяет эти три ворота.

## 10. Backup, rollback, аварийное восстановление

Каноническая процедура — D04_DEPLOY.md (принятый INF-05, 4aaf8df).
Для каждого хранилища свой новый приватный BACKUP; пример middleware:

```bash
python -m scripts.db_backup backup --state "$DB_PATH" --out "$BACKUP"
python -m scripts.db_backup verify --backup "$BACKUP"
python -m scripts.db_backup restore-verify --backup "$BACKUP"
```

restore-verify — репетиция на временной копии, не восстановление
рабочей БД. --overwrite только для подтверждённой предыдущей пары.
При journal и после проверки смерти владельца:
`python -m scripts.db_backup unlock --out "$BACKUP"`, затем
`python -m scripts.db_backup repair --out "$BACKUP"`, затем verify.
Не удалять постоянный guard. До публикации journal после SIGKILL
могут остаться приватные scratch-файлы без доказуемой принадлежности;
не удалять их автоматически. Не считать повреждённые или неизвестные
артефакты валидными.

1. Прекратить подачу заданий при работающем управляющем контуре.
   `python -m core.rollback_guard pause --middleware "$DB_PATH" --staging "$STATE"`.
   Внешние маркеры .rollback-paused сохраняются при замене SQLite.
2. Проверить оба слота/claims, выполнить A02 только для middleware,
   для staging --status. При unknown/active откат запрещён.
3. Независимо подтвердить остановку всех рабочих процессов ОС.
   Вернуть согласованный предыдущий SHA при необходимости. Старый код
   может не знать внешний маркер: не запускать legacy до сверки.
4. `python -m core.rollback_guard check --middleware "$DB_PATH" --staging "$STATE"`
   — предварительная проверка, не удерживает guard после выхода.
   Фактическое восстановление обоих файлов — только под непрерывным
   Python-контекстом core.rollback_guard.rollback_window(middleware, staging)
   по D04. Это не CLI восстановления и не остановка ОС. Проверить
   бэкапы/целостность, sidecars удалять только у остановленных целей,
   исходные бэкапы не перезаписывать.
5. Сверить потерянные opt-out, бюджет/начисления, CRM, сессии.
   Маркеры не снимаются автоматически или resume. Снятие — только
   отдельное решение оператора после остановки/сверки. Повторить
   preflight/diagnostics и GET health/ready; media gate не снимать.
6. Журнал: SHA до/после, sha256 бэкапов, время, проверки, потери,
   решение и ответственный. При сомнении сохранить запрет допуска.

## 11. Офлайн-команды и граница оператора

До допуска к реальному звонку можно выполнить на синтетической БД/CI:

```bash
python -m pytest -q tests/integration/test_d06_operator_cli.py tests/integration/test_d04_deploy.py
python -m scripts.d05_audit --check-ci --json
python -m scripts.d06_load --sessions 10 --overload 8 --fault-rounds 1 --restart-rounds 1 --history stream --out d06-cli-results
```

D06 runner требует чистые tracked files Git и новый каталог артефактов,
проверяет SHA, все exit codes и семантику JSON; он не обращается к live
телефонии. CI short profile сохраняет manifest/logs/JSON. Long:
--sessions 100/500/1000, opt-in workflow по D03_LOAD.
D05 --check-ci требует gh/авторизацию, проверяет исторический реестр.

| Ворота | Автоматизировано/офлайн | Только оператор |
| --- | --- | --- |
| Вход | private paths/schema/disk/secret presence, limit=1, backup/repair/guard, readiness, CI audit | ротация ключей, реальная лицензия/формат FreeSWITCH, разрешённые номера/портал, тарифы, сервисы и модели |
| E01 | CLI, synthetic TCP ESL/WS/PCM, durable slot, WAV, CRM readback, расчёт из переданных CDR | реальный вызов, согласие на запись, слышимость обеих сторон, настоящие CRM/файл/права, фактические CDR/начисления |
| E02 | 100/500/1000 synthetic endurance, перегрузка, fault/restart, отчёты/инварианты | авторизованные 5→25→100, измерение слышимого P95/barge-in, сверка каждого реального CDR/CRM, решение о ступени |
| E03 | synthetic crashes/reconcile, external pause, rollback тестовых DB, ресурсы до 1000 | 8h live Linux soak, host/native/provider, остановка ОС, реальная сверка/откат, решение о пилоте |

Офлайн не разрешает платные API, production, повышение limit=1 или
снятие media gate. Секреты и реальные номера в документы/логи не попадают.
