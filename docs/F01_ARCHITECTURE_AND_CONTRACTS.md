# F01 — архитектурный аудит и контракты Voice Scenario Studio

Дата: 15.12.2026. Статус: архитектурное решение для приёмки владельцем; F02 не начат. Область: офлайн-проектирование, без изменения исполняемого кода, телефонии, секретов и production. Генеральный план: [F_COMMERCIAL_PLATFORM_PLAN.md](F_COMMERCIAL_PLATFORM_PLAN.md).

## 1. База и метод проверки

Принятая программная ревизия D06/R6: a499225b006d73febc9a2f72dcf2373d39bc858d. База данного аудита: 519e0984a9874d677be12e8195955a111e798bc7, HEAD dev/voice-stability; коммит генерального плана, CI 49539968732 completed/success. Доказательства D06 не пересчитаны: 631 тест, 471 integration/e2e + 160 unit; большие нагрузки eec6534/49499470278 остаются историческими. E01–E03 0/3. Оценки 95/85/85/70/55 неизменны.

Выполнена адресная проверка исходников через GitHub на фиксированном SHA (не только README). Ниже — карта проверенных контрактов и ограничений. Это архитектурный аудит интеграции, не повторный исчерпывающий аудит безопасности всего репозитория и не запуск новых тестов локально.

## 2. Карта фактических интеграционных точек

Все ссылки относятся к базе 519e0984a9874d677be12e8195955a111e798bc7.

| Код | Фактический контракт | Решение F |
|---|---|---|
| [scenarios/engine.py](../scenarios/engine.py), [base.py](../scenarios/base.py), config/scenarios/*.yaml | YAML загружается в память; имя, голос, лимиты, шаблон промпта, intent_actions, ПОАП; нет неизменяемого графа, версии и аудиоманифеста | Не расширять YAML до второго конкурирующего графового движка. F — отдельный домен, импорт YAML только в черновик с проверкой |
| [core/call_handler.py](../core/call_handler.py) | Старый обработчик ScenarioEngine/Yandex Realtime; не доказан маршрут end-to-end | Не включать в него F на первом срезе |
| [core/sales_dialogue.py](../core/sales_dialogue.py) | QualificationDialogue: фиксированные вопросы, on_response_played/interrupted, сохранение snapshot; тестовый сценарий, не создаёт реальную заявку | Использовать семантику согласия и тесты B08, не превращать фиксированный класс в редактор |
| [core/streaming_contracts.py](../core/streaming_contracts.py) | PCMFormat, Recognition(text, final), SpokenDelta, StreamingSTT/LLM/TTS, MediaSink.write/flush | Переиспользовать формат/STT/sink; отдельный тип решения и аудио, не кодировать ID клипа в SpokenDelta |
| [core/streaming_turn.py](../core/streaming_turn.py) | Текст→TTS→PCM, backpressure, кадры до 320 байт, flush при отмене | Новый recorded playback по тому же media-контракту; не имитировать TTS |
| [core/duplex_conversation.py](../core/duplex_conversation.py) | respond привязан к stream_turn; greeting и dialogue hooks, ограниченные очереди, recognition, interrupt с ожиданием отмены до 3 с | После отдельного доказательства выделить малый интерфейс ответа; не менять default-поведение D06, не дублировать всю FSM |
| [core/freeswitch_media.py](../core/freeswitch_media.py) | MediaBridge: PCM16 до 320 байт, pacing, single in-flight frame, flush через break ACK, close | ACK != подтверждение слышимой остановки; F09 офлайн, акустика E |
| [core/legacy_call_session.py](../core/legacy_call_session.py) | UUID и резерв до originate; release только ACK + terminal + handler done; неизвестность удерживает слот | Только отдельный авторизованный стенд, не производственный API |
| [core/provider_state_store.py](../core/provider_state_store.py) | staging reservation, quarantine, queue, sales snapshots, opt-out, CRM delivery, budget | Не использовать staging DB как production; не объединять резервы неявно |
| [middleware/api.py](../middleware/api.py) L48–78,160–194,237+,570+ | X-API-Key; PrivateRoute авторизует мутации; start/resume вызывают безусловный media gate 503 | F API отдельно; никакого ключа middleware в браузере; запрет не снимать |
| [middleware/app.py](../middleware/app.py) | Startup поднимает DB, восстанавливает очередь и подключает ESL; wildcard CORS | F dev-server не импортирует/не запускает этот lifecycle, отдельная auth и same-origin |
| [middleware/models.py](../middleware/models.py), [database.py](../middleware/database.py) | SQLite/WAL, calls/deals, outbound_queue_jobs, outbound_session, crm_outbox, voice budget; модель deal не multi-tenant | Не мигрировать автоматически на F02; расширение через явный адаптер и будущую отдельную миграцию |
| [middleware/queue.py](../middleware/queue.py) | durable claim/attempts/circuit/callback, единый слот, локальное расписание, retry confirmation | F campaign = план и назначение, не вторая очередь фактических звонков |
| [middleware/outbound_session.py](../middleware/outbound_session.py) | BEGIN IMMEDIATE, pause/consent/slot/budget claim; terminal+calls release, A02 recheck | Один владелец фактического originate/резерва; не создавать параллельный диспетчер |
| [middleware/contact_consent.py](../middleware/contact_consent.py) | Проверка contact_opt_out, suppress привязан к UUID занятого слота | Отсутствие opt-out не доказывает согласие; нужен отдельный положительный правовой допуск |
| [core/voice_budget.py](../core/voice_budget.py), [voice_accounting.py](../core/voice_accounting.py) | integer micro-RUB, атомарный резерв, CDR/settlement отдельно от terminal | F плановый бюджет не является биллингом; фактическое списание только существующий ledger |
| [middleware/crm_outbox.py](../middleware/crm_outbox.py) L14–65,102+,155+ | В одной транзакции с calls: проверка local/remote binding, comment и ограниченный stage; readback/unknown | Не расширять на произвольное создание задач без контракта, разрешения, dedup и приёмки |
| [middleware/bitrix.py](../middleware/bitrix.py), middleware/crm_recording.py | REST, синхронизация сделок, защищённая доставка записей | Адаптер CRM; не передавать браузеру OAuth или URL upload без серверной проверки |
| [core/private_storage.py](../core/private_storage.py), [rollback_guard.py](../core/rollback_guard.py) | POSIX приватные файлы/sidecars, запрет symlink/hardlink, внешняя pause, recovery guard | Использовать для F хранилища и продумать согласованное восстановление трёх раздельных контуров |
| ui/templates/deal.html, [ui/static/app.js](../ui/static/app.js) | Базовая форма очереди и выбора YAML-сценария; не редактор | Новый UI, старый не ломать |
| [scripts/staging_smoke.py](../scripts/staging_smoke.py), scripts/staging_duplex_call.py | Явный внутренний smoke, free/qualification, local/probe/yandex | Не запускать из F UI; E — операторская процедура |
| [.github/workflows/voice-stability.yml](../.github/workflows/voice-stability.yml) | push только dev/voice-stability, PR main; 4 обязательных offline jobs и opt-in long | Перед разработкой отдельной ветки добавить её в триггер на этой ветке; не менять main |

## 3. Архитектурные решения (ADR)

ADR-01. Модульный монолит F, отдельный Python package `voice_studio/`, отдельное приложение FastAPI и отдельный frontend. В dev/test нет ESL, внешнего CRM, облачных клиентов по умолчанию. В MVP запуск только офлайн. Не добавлять брокер, микросервисы или PostgreSQL без измеренной необходимости.

ADR-02. Раздельные хранилища: Studio DB содержит сценарии/аудиометаданные/опыт/черновики кампаний; middleware DB — источник истины реального допуска, очереди, звонка, opt-out, бюджета и outbox; staging DB — только стенд. Никаких cross-DB FK, неатомарных dual writes, совместного file overwrite. События через долговечный идентифицированный контракт, подтверждение после commit, повтор безопасен. При будущей live-интеграции нужен middleware-side pin/admission binding и положительный допуск в той же транзакции, что claim; недоступность F/разрыв связи не разрешает вызов. Сначала офлайн mock.

ADR-03. Граф — декларативные данные с версией схемы. Исполнитель — детерминированная FSM/граф с ограниченными циклами; LLM только классификатор/генератор черновика, не интерпретатор исполняемого кода. Нет eval, произвольных URL/SQL/команд, file path от модели.

ADR-04. Основной голос — подтверждённая PCM-запись человека. Гибрид и синтез отдельными режимами позже. Записанный голос не равен живому оператору; достоверная идентификация помощника и честный ответ на прямой вопрос. Не маскировать рекламу сервисной формулировкой.

ADR-05. Опубликованный граф и аудиоманифест неизменяемы, pinned на сессию. Заменить файл на диске нельзя; новая запись — новый asset ID. Согласование привязано к digest, не к редактируемому названию.

ADR-06. Отделить offline simulation от live execution. Ни F API, ни frontend, ни импорт, ни планировщик не имеют маршрута к originate в F01–F10. Допуск F11+ сам по себе не снимает E-gate; отдельная приёмка actual media route и F17. Оставить максимум один активный вызов.

ADR-07. Безопасность по умолчанию: org-scoped RBAC на сервере, отдельные браузерные сессии, private same-origin, запрет PII/секретов в Git. Первоначальный admin создаётся оператором вне HTTP через отдельный CLI; нет default credentials/саморегистрации. F02 выбирает и тестирует конкретную библиотеку хеширования/сессий, не изобретает криптографию.

ADR-08. Автоматический сбор событий, пакетный анализ опыта, предложения только черновиком. Никакой автопубликации после звонка. Статистика по заранее заданным экспериментам; живой коммерческий эффект не выводить из симуляции.

ADR-09. CI: документация F01 остаётся в dev/voice-stability с действующим CI. Для F02 предложена `dev/voice-scenario-studio` от принятого F01 SHA; первым изменением на ней добавить собственный push-триггер (с сохранением старого), проверить запуск четырёх существующих обязательных jobs. Ветка пока не создаётся; это решение о дальнейшем процессе, не начало реализации. Main не трогать. Если отдельная ветка не принята, продолжение в dev/voice-stability допустимо только по решению владельца.

## 4. Предлагаемая структура каталогов

```
voice_studio/
  app.py, settings.py          # standalone composition root
  auth/                       # session, org membership, policy
  domain/                     # graph, versions, approvals, result contracts
  storage/                    # transactions, migrations, repositories, assets
  api/                        # typed requests/responses, redacted errors
  generator/                  # structured draft proposals, knowledge
  recording/                  # ingest, QC, conversion
  runtime/                    # pure decision, clip player, offline adapter
  simulation/                 # fixtures, text/audio simulation
  campaigns/                  # plans and offline assignments, not originate
  experiments/                # immutable assignments and analysis
  experience/                 # event ingest and review proposals
  integrations/               # ports; mocks by default; live gates later
frontend/voice-studio/        # React + TypeScript; separate from ui/
tests/unit/test_f*.py
tests/integration/test_f*.py
tests/e2e/test_f*.py
docs/F*.md
```

Не импортировать legacy middleware.app или глобальные сетевые singleton из нового composition root. Общие безопасные доменные функции/PCM-контракты разрешено импортировать после проверки отсутствия side effects. Не копировать старый глобальный API key в новую SPA. Тестовые fixtures синтетические.

## 5. Контракт графа v1

Проект контракта для F02, не существующий API. Все неизвестные поля отклоняются. UUID канонические; конечные enum; ограниченные строки, списки, глубина. Нормализация Unicode и запрет управляющих символов; полная проверка целостности ссылок.

```json
{
  "schema_version": 1,
  "scenario_id": "00000000-0000-4000-8000-000000000001",
  "revision": 1,
  "entry": "greeting",
  "voice_profile_id": "demo-voice",
  "limits": {"max_turns": 12, "max_duration_s": 180, "max_node_visits": 3},
  "nodes": [
    {"id":"greeting","type":"say","utterance_id":"hello","next":"need"},
    {"id":"need","type":"ask","utterance_id":"need_question","routes":[
      {"intent":"conditioning","target":"finish"},
      {"intent":"ventilation","target":"finish"}
    ],"fallback":"clarify"},
    {"id":"clarify","type":"ask","utterance_id":"clarify_question",
      "routes":[{"intent":"conditioning","target":"finish"},{"intent":"ventilation","target":"finish"}],
      "fallback":"finish"},
    {"id":"finish","type":"end","outcome":"completed","utterance_id":"goodbye"},
    {"id":"stop_contact","type":"end","outcome":"do_not_contact_requested","utterance_id":"opt_out_ack"},
    {"id":"stop","type":"end","outcome":"declined","utterance_id":"stop_ack"}
  ],
  "global_routes":{"opt_out":"stop_contact","refusal":"stop","unsafe":"stop"}
}
```

Пример иллюстративный, с разрешёнными внутренними ссылками графа; связанные текстовки, профиль и аудиоманифест задаются отдельно, поэтому это не готовая к публикации версия. При проверке достижимости учитывать глобальные рёбра из каждого нетерминального узла. Глобальные критические события должны поддерживаться самим runtime даже при дефекте черновика. Отказ не может быть переопределён графом. Запись запрета — обязательное системное действие независимо от текста/наличия клипа; небезопасная ситуация не должна ошибочно учитываться как коммерческий отказ.

Типы MVP: say, ask, end; сохранение фактов и маршрутизация — атрибуты ask; clarify — ask с ограниченным числом повторов. F04+: condition, subgraph, fact, approved_lookup, specialist_request, callback_request; переходы по строгому enum и типизированным предикатам, без произвольного кода. opt-out — системное действие, а не произвольный узел. Полный каталог типов фиксируется по стадиям, неподдержанные типы отклоняются.

Валидация: уникальные ID, ровно один entry, все ссылки разрешены, все узлы достижимы, путь к end у каждого достижимого узла, каждый цикл имеет ограничение посещений и гарантированный выход, fallback обязателен, приоритет критических событий, несовместимые/дублирующиеся intent запрещены. Лимиты первого среза как гипотеза: до 200 узлов, 800 рёбер, 500 utterances, 10 вариантов на реплику, до 30 ходов и 300 с; строго меньшие по сценарию. F02 проверяет значения и нагрузку, может уменьшить лимиты. Драфт может быть неполным, но не публикуется.

## 6. Версии, согласование, конкурентность

Редактируемый draft с revision counter; PATCH требует expected_revision / If-Match, 409 при гонке. Версия создаётся snapshot, затем проверки и утверждения на digest. Переходы:
- draft → text_approved (валидный граф и текст, утверждает руководитель);
- text_approved → recording → audio_ready (полный набор проверенных клипов);
- audio_ready → tested (симуляции на точном digest);
- tested → published_offline (атомарная публикация manifest);
- published_offline → archived; live_eligible не доступно до отдельного допуска F17/E.

Изменение графа/текста создаёт новую ревизию и инвалидирует зависимые утверждения. Изменение аудио — новый asset и повторная проверка digest. Canonical serialization: versioned JSON, стабильный порядок ключей, UTF-8, ограниченные типы, SHA-256; правила нормализации закрепить тестами. Manifest включает graph digest, text digest, IDs+SHA256 оригинала/телефонного PCM, voice profile, версию knowledge/policy и подтверждения. Не считать hash авторизацией. Публикация атомарная по expected revision; повторный запрос с тем же idempotency key возвращает тот же результат, иной payload — 409. Active run pin неизменяем; архив не удаляет используемую версию.

## 7. Модель данных F02

SQLite с FK ON на каждом соединении, WAL на поддерживаемом хосте, synchronous=FULL для критического состояния; транзакции с явным rollback. Отдельный STUDIO_DB_PATH (приватный, не совпадает с DB_PATH или staging STATE, с проверкой inode/path/sidecar). Версионные forward migrations, checksum, транзакция, backup перед изменениями, отказ запуска при неизвестной/частично применённой схеме; не вызывать legacy init_db. Reversible через проверенный backup, не destructive down по умолчанию.

| Сущность | Ключевые поля/ограничения |
|---|---|
| organizations, users, memberships | org UUID, user UUID, unique membership, role enum, enabled |
| sessions | hash opaque token, user, expiry, revoked, rotation; не plaintext |
| scenarios | org, scenario UUID, name, draft_revision, timestamps |
| scenario_drafts | org/scenario, revision, graph JSON, digest, optimistic CAS |
| scenario_versions | org/scenario/version, immutable graph/text/manifest digest, state, created_by; unique version |
| utterances | org/graph scoped stable ID, text, locale, text digest |
| voice_profiles | org, profile, speaker consent reference/status, version |
| audio_assets | org, asset UUID, voice profile, text digest, original/PCM hashes, sizes/duration, QC state, immutable storage key |
| scenario_approvals | org/version, kind, digest, actor, time, decision, reason |
| simulation_runs | org/version/digest, fixture set, seed/model revision, results, metrics |
| audit_log | org, actor, action, entity, outcome, timestamp, request ID; no raw secrets/PII |

F02 реализует только этот минимальный набор; остальные сущности добавляются последующими миграциями: knowledge_items F06; campaigns/contact plans F11; experiments/assignments F12; call_events/experience F13; improvement_proposals F14; crm_outcomes F15. Сложные узлы можно хранить в canonical graph JSON, не поддерживать одновременно редактируемые независимые SQL node/edge и JSON источники. Индексы по org+ID, уникальные составные ключи и FK не допускают cross-org связи; все выборки scoped по проверенному membership, а не org из тела запроса.

## 8. API и авторизация

Предлагаемый prefix /studio/api/v1, отдельный router/app. Ошибки 400/401/403/404/409/413/422/429/503 с безопасным code и request_id; не возвращать raw validation payload, путь диска или токен. Для чужого org-ресурса 404, audit сервером. Все методы, включая GET аудио, требуют авторизации кроме минимального health/login. Auth cookie Secure HttpOnly SameSite, CSRF для мутаций, ограничение попыток, expiry/revocation. Dev только loopback; для микрофона HTTPS или localhost; встраивание в Битрикс позже с отдельным протоколом идентификации и frame-ancestors.

| Метод / путь (после prefix) | Назначение | Этап |
|---|---|---|
| POST /auth/login, /auth/logout; GET /me | Сессия, роли | F02 |
| GET /organizations | Доступные организации | F02 |
| GET/POST /scenarios; GET /scenarios/{id} | Список/черновик | F02 |
| PATCH /scenarios/{id}/draft | CAS редактора | F02 |
| POST /scenarios/{id}/validate | Структурные ошибки | F02/F04 |
| POST /scenarios/{id}/versions; POST /versions/{id}/approve | Snapshot и согласование | F02/F04 |
| POST /generation/jobs; GET /generation/jobs/{id} | Асинхронный черновик, не публикация | F05 |
| GET/POST /voice-profiles; POST /audio/assets; GET /audio/assets/{id} | QC/запись/защищённое чтение | F07/F08 |
| POST /versions/{id}/simulate; GET /simulations/{id} | Офлайн-тест | F10 |
| POST /versions/{id}/publish-offline | Только после полного gate | F10 |
| GET/POST /campaigns; POST /campaigns/{id}/validate | Черновик кампании | F11 |
| POST /experiments; GET /experiments/{id}/report | План и результаты | F12 |
| GET /experience; POST /proposals/{id}/review | Опыт и решение | F13/F14 |

F02 не реализует заглушки, которые возвращают успешный статус невыполненной операции. Неподдержанные маршруты отсутствуют или явно not implemented. Никакого /start-call или /resume в F02. Admin CLI только для bootstrap, без опубликованных секретов. Rate limits, pagination, body size и timeouts задаются явно.

## 9. Контракт решения runtime и аудио

Вход: pinned version digest, session UUID, node ID, bounded state (факты и источники, turn index, visited counts), final transcript, допустимые intent/target IDs. STT partial не вызывает коммерческий переход. Решение классификатора: enum intent, извлечённые типизированные facts, optional confidence, evidence spans. Отдельно проверяются границы, enum, допустимость перехода и отсутствие ложного согласия. Ответ модели — untrusted data; запрет действия вне графа и политики.

Результат чистого движка: next_node, selected utterance/asset ID, fact updates, outcome draft, critical flag, reason. Ни один результат не означает, что CRM/перезвон/перевод исполнены. Действия через отдельный подтверждаемый порт с идемпотентностью; на первом срезе только локальное наблюдение.

Порядок одного turn:
1. Зафиксировать final transcript/turn ID, проверить критические правила.
2. Вычислить переход; при неоднозначности — ограниченное уточнение.
3. Проверить manifest, доступность и hash файла до воспроизведения.
4. Стримить PCM16 LE mono 8kHz кадрами до 320 байт (20 ms при полном кадре), без TTS; backpressure.
5. Только при нормальном завершении playback на границе транспорта отметить delivered. ACK не доказывает слышимость; прерванный вопрос не считается заданным.
6. При barge-in отменить producer, дождаться подтверждённого flush, исключить устаревшие frames. При stall/flush error прекратить сессию; не запускать второй producer. Таймауты ограничены; живые latency проверяются отдельно.
7. Сохранить результат/событие. Повторный turn ID не создаёт повторный побочный эффект.

F09 seam: сначала отдельный `RecordedResponsePlayer` по MediaSink и тесты с fake sink. Затем минимальная параметризация respond в duplex_conversation через внутренний интерфейс ответа/проигрывания, default legacy path идентичен. Существующий stream_turn и TTS остаются неизменными, если иной diff не доказан необходимым. Интеграция проверяется на D01/D03 офлайн stand, не через middleware start. Запрещены monkeypatch в production для обхода gate и fake TTS с клипами в text token.

## 10. Хранилище аудио и QC

Upload/browser capture → приватный временный файл с ограничением размера → проверка формата декодированием, без shell и remote protocol → преобразование с лимитом CPU/time/output → QC → ручное подтверждение соответствия тексту → атомарная публикация нового asset. Browser MediaRecorder может отдавать WebM/Opus или другой поддерживаемый формат; не считать расширение WAV доказательством формата. Оригинал сохранять без подмены, нормализованный мастер и PCM — производные.

Пути определяет сервер по UUID/hash, не filename/URL от пользователя; no symlinks/hardlinks, private_parent/private_fd на POSIX, read-only verified access, отсутствие public static mount. Хеши и metadata хранятся в DB; файловая запись и DB не одна транзакция: использовать staging→ready с recovery, отсутствие/повреждение блокирует доступ, orphan cleanup только после проверки ownership и ссылок. Сначала ограничить размер входа (например 20 MiB), длительность одной реплики (например 60 с), число файлов и общий quota; конкретные лимиты F07 подтверждает тестами. Никаких настоящих голосов в public Git. Тестовые PCM генерируются.

Разрешение диктора: scope использования, отзыв/expiry, запрет новой публикации при недействительном статусе, дальнейшая судьба существующих версий по утверждённой политике. Критический отзыв блокирует новые сессии; не удалять asset активного разговора без безопасного завершения.

## 11. События, кампании и финансовый контур

Event envelope v1: event_id UUID, source, schema_version, org_id, session_uuid, scenario_version_digest, experiment_assignment_id nullable, sequence, type, occurred_at UTC, payload typed/redacted. Unique (source,event_id) и (source,session_uuid,sequence); duplicate same digest no-op, conflicting payload quarantine, gaps/out-of-order recorded and reconcile. Immutable event log, derived projections rebuildable. Разделять raw transcript/audio и публичные/агрегированные метрики. F13 ingestion идемпотентен, ack только после durable commit; ошибки аналитики не снимают lock звонка и не откатывают факт контакта.

F11: campaign draft и offline assignment, без независимого worker originate. Положительное основание звонка, purpose, scope, expiry, evidence reference, contact identity, suppression и timezone проверяются перед назначением и непосредственно в будущем admission. Существующий contact_consent только suppression; для production нужен отдельный проверяемый positive consent/eligibility gate и atomic pin в middleware transaction. Запрещён автоматический рекламный набор; классификация юридически принимается отдельно. Отказ из любой ветки — запись suppression через владельца живого слота, before release; при недоступности persistence fail-closed, остановка дальнейших контактов до сверки. Один authoritative owner реального слота и бюджета; staging и middleware не использовать одновременно для обхода ограничения.

Campaign budget — дополнительный верхний лимит, не отдельное списание. Live ledger micro-RUB из VoiceBudget/voice_accounting, фактическое settlement только сверенный CDR, unknown retains reserve. Будущий атомарный admission учитывает и campaign allocation, и глобальный бюджет в одном authoritative store либо не допускает вызов. Отдельная миграция и crash tests обязательны. Никакого финансового зачёта из симуляции.

## 12. CRM и защита данных

Port: read_contact/read_deal, stage_result, deliver_recording, reconcile (read-only by default). F01–F10 fake adapter only; F15 read/write contracts с разрешённым portal/org/binding, конкретными полями и operation IDs. Существующий crm_outbox создаёт comment и некоторые stage updates, не поддерживает произвольные задачи/создание сделки. Новые операции имеют отдельную idempotency key, revalidation binding, подтверждение/unknown/readback; запрещён blind retry. Не писать CRM из LLM. Финансовая атрибуция — по подтверждённому CRM ID и уникальному session/assignment, не по телефону как единственному ключу. No contact/deal auto-create до отдельного согласования.

Безопасность: публичный репозиторий; секреты и PII вне Git, локализация/передача/retention и договоры провайдеров — отдельная операторская и правовая проверка. Политика по 38-ФЗ, 126-ФЗ, 152-ФЗ и маркировке требует актуальной правовой проверки перед запуском. В F02–F16 тесты cross-org, IDOR, CSRF, traversal, upload limits, malicious graph/prompt, unsafe URL, audit, backup/restore. F storage backup/restore rehearsal отдельно; согласованный rollback нескольких БД и suppression/budget/CRM — блокер live, нельзя восстанавливать только одну БД и возобновлять звонки.

## 13. Эксперименты и база опыта

Assignment pinned по уникальному контакту и эксперименту, seed/stratum/version; контрольная группа, не менять вариант в ходе контакта. Метрики по всем назначенным и отвеченным отдельно; окно конверсии, минимально значимый эффект и остановка задаются заранее. 10×10 — скрининг, не доказательство победителя. Для 10% vs 15% ориентир ~685–700 независимых наблюдений на группу, без поправок множественных/повторных тестов; F12 реализует расчёт. Не оптимизировать за счёт жалоб, запретов, качества заявок. При критическом нарушении остановка независимо от KPI.

F13: event log, неизвестные вопросы, ошибки маршрутизации, удачные моменты, отказы, CRM outcomes. Сбор после каждого, пакетная аналитика и репрезентативная выборка. F14: proposal с evidence IDs/таймкодами, denominator/segment, альтернативами, diff, новыми клипами, тестами и экспериментом. Только ручное согласование, новый version; никогда не менять published graph. F06 подтверждает источники и применимость опыта продаж, F01 не утверждает численные внешние результаты.

## 14. Реестр технических рисков и блокеров

| ID | Приоритет | Факт/риск | Закрытие |
|---|---|---|---|
| F-R01 | P0 live | middleware media gate 503; staging не production | F09 offline seam, отдельно принятый реальный адаптер, E/F17 |
| F-R02 | P0 | Старый auth API key и CORS не multi-tenant | F02 separate auth/RBAC, origin tests |
| F-R03 | P0 live | Suppression != доказуемое положительное основание | F11 policy + атомарный допуск, правовая приёмка |
| F-R04 | P0 | SpokenDelta и TTS нельзя использовать как clip ID | F09 explicit player contract |
| F-R05 | P0 | Раздельные резервы и cross-store crash | F11/F17 authoritative slot/budget, atomic admission/recovery |
| F-R06 | P0 | Аудиофайл и запись DB не атомарны | F08 immutable asset, recovery, manifest tests |
| F-R07 | P0 live | CRM outbox ограничен comment/stage | F15 typed operation, dedup/readback, отдельная приёмка |
| F-R08 | P0 | Публичный Git, риск секретов/PII | Операторская ротация/проверка, private data, CI synthetic |
| F-R09 | P1 | Существующий workflow не запускает push новой ветки | F02 first commit trigger, четыре gates |
| F-R10 | P1 | Ложная точность LLM/голоса/конверсии | Независимый эталон F10, эксперимент F12 |
| F-R11 | P0 live | ACK flush не равен слышимому stop | E02 actual acoustic measurements |
| F-R12 | P1 | Новые зависимости и ОС для browser/audio | F03/F07 lockfile, лицензии, Linux/Windows CI |

Это архитектурные риски/ограничения, не заявление о новых дефектах принятого D06. F-R01/03/05/07/08/11 — блокеры коммерческого допуска; не требуется их закрывать, чтобы завершить документационный F01.

## 15. Декомпозиция с критериями и зависимостями

| Stage | Зависит | Обязательный deliverable и gate |
|---|---|---|
| F02 | F01 принят | Separate app, DB/migrations, auth/RBAC, draft CAS, strict graph schema; no ESL/network, cross-org and rollback tests; CI нового branch |
| F03 | F02 | Русский интерфейс, layout и роли; Playwright screenshots и keyboard flows; визуальная приёмка |
| F04 | F02–03 | Редактор say/ask/end, drag/drop, validate, revision conflicts, approval; Playwright create/edit graph |
| F05 | F04 | Structured generation provider/mocks, bounded inputs, diff, reject invalid output; no publish |
| F06 | F05 | Knowledge provenance, review, verified sources, product facts, no external untrusted instructions |
| F07 | F04 | Browser capture/preview/re-record/import, permission denied/error handling, supported formats |
| F08 | F07 | PCM/QC/private store, manifest, missing/changed clip and crash recovery; no publish without assets |
| F09 | F08 | Recorded player + pure router + offline duplex seam, barge-in/flush/disconnect tests; D06 default preserved |
| F10 | F05,06,09 | Independent text/audio scenarios, complete critical routes, version digest pin, publish-offline |
| F11 | F10 | Campaign draft/eligibility/budget/timezone, opt-out, no live route, authoritative admission design and fault tests |
| F12 | F11 | A/B/n immutable random assignments, metrics/size calculation, fixed windows/stopping, test reproducibility |
| F13 | F09,11 | Durable typed event ingestion, dedup/replay, redaction, experience categories |
| F14 | F06,12,13 | Batch review proposals with evidence, manual approval and new draft |
| F15 | F11–14 | CRM adapter/typed operations, reconciliation, financial attribution; fake/live separate |
| F16 | F02–15 | Full security/functional/visual/restore audit, no open blocking defects, independent review |
| F17 | F16 + E + operator/legal | Separate real media acceptance, E01–E03 applicable regression, bounded pilot authorised by owner |

First vertical slice: F02–F04 → F07–F09 → minimal deterministic F10, with hand-authored single scenario and synthetic clips. F05/F06 can be developed after F04 in parallel logically; full F10 still needs them. No live gate in this slice. This refines the linear roadmap, not a scope reduction. Implementation stages accepted individually; no automatic continuation without owner authorization if not granted.

## 16. Test strategy and evidence

Existing mandatory regressions: offline, legacy-collection, windows-smoke, windows-b06. Preserve 631 historical collection baseline and existing tests; new collection may increase, no skip/xfail/filter masking. D06 long evidence remains historical; rerun only by scope and exact SHA. Test new package with isolated temporary DB, simulated providers and assets; Linux POSIX private permissions, Windows offline compatibility. Playwright for graph and browser flows with synthetic audio; manual microphone capture/preview separately before F07 acceptance. Browser UI must not need live FreeSWITCH.

Gate matrix:
- unit: graph schema, reachability/loops, transition precedence, facts, CAS, permissions, digest, assignment and statistics;
- integration: concurrent edits/publish, schema migration failure/restart, file corruption and orphan recovery, playback cancel/flush and no stale frames, DB busy/error, event dedup/gaps, CRM replay;
- e2e: create→approve→record/upload synthetic→validate→simulate→publish-offline→select version→offline conversation→experience proposal;
- adversarial: cross-org access, malformed graph, prompt injection, revoked consent, unavailable store, stale manifest, missing clip, direct attempts to originate via F API/UI;
- live: separate actual acoustic P95, barge-in, SIP terminal/recording, CDR/CRM, no duplicates, 5→25→100, 8h soak and recovery per E runbook.

Evidence per stage: exact commit SHA, CI run/job IDs, test command/output, fixture/manifest digest, tested OS, new vs historical evidence, known limitations, open blockers and acceptance owner. No fake live success or numerical readiness increase.

## 17. F01 deliverables and acceptance

Completed in this document:
- audit of actual integration points on pinned SHA;
- ADR and proposed independent package/DB/auth/branch;
- proposed graph/version/API/audio/runtime/event/CRM contracts;
- scope of F02, dependency roadmap, risk registry, regression and live gates.

Pending decisions delegated to F02 implementation/owner review: exact auth and migration libraries, frontend version/dependency lock, graph limits/calibration, F branch creation and CI wiring, approved corporate knowledge and legal review. No hidden assumption that owner has accepted legal/voice recording terms. F01 is documentation only; no code, API, database or live tests added. Existing E01–E03 remain open. No automatic new work beyond F01. Next requested stage F02: initialize isolated domain/API/data/auth with tests and CI before design or media changes.
