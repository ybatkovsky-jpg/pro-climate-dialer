# ADR F11 — authoritative admission
Статус: проект архитектурного решения, не разрешение на live. F11a: локальный Windows gate 28 passed (сообщение владельца), SHA 07aebbc, Studio frontend 49634850006 success. Main gate 49634850047 на момент сообщения выполнялся.

## Решение
Studio DB v9 хранит исключительно черновики кампаний, контактные основания, локальные стоп-листы, dry-run и неизменяемые offline assignments. Ни один результат не является разрешением на звонок. Нет worker, originate, ESL, live route, финансового settlement или резерва реального слота. Offline budget в целых micro-RUB — оценка верхней границы, не проводка.

Middleware DB — единственный authoritative store для будущего реального допуска, очереди, positive eligibility, suppression, слота, глобального и campaign budget. Не использовать Studio и staging как альтернативные источники допуска. Один владелец слота и резерва. Между БД нет FK; только org/campaign/version/assignment IDs, digest и проверяемые immutable snapshots. При недоступности или рассогласовании — отказ, не fallback.

## Будущий протокол (не реализуется в F11)
1. Импорт immutable планов в middleware отдельной авторизованной операцией; idempotency key + canonical payload digest. Same key/same digest возвращает существующую запись; конфликт quarantine. Studio не получает возможность dispatch.
2. Перед каждым фактическим допуском в одной write transaction middleware повторно проверяет positive basis и evidence, purpose/scope, expiry на весь разрешённый интервал, актуальный opt-out, timezone, допустимые попытки, publication/QC snapshot и актуальные лимиты. Юридическую достаточность основания утверждает ответственный оператор; наличие строки в Studio недостаточно.
3. В той же транзакции CAS очереди, unique admission identity, reserve slot, reserve global budget и campaign allocation. Campaign budget дополнительный потолок, не второе списание. Все суммы integer micro-RUB. Не хватает любого ресурса — rollback без dispatch. F11 назначения не расходуют ни один из этих ресурсов.
4. Durable outbox intent в той же транзакции; внешний эффект только после commit и только существующим авторитетным владельцем транспорта. Никакого независимого campaign worker. Корреляция с уникальным session UUID. Нельзя обещать exactly-once внешнего вызова при неизвестном результате; при ambiguous originate — quarantine, retain slot/budget, reconciliation, без слепого повторного originate.
5. Settlement только по сверенным CDR и idempotent event key, release slot только после достоверного terminal state и persistence обязательных событий. Unknown retains reserve. Никакого settlement из simulation.
6. Opt-out/refusal/do_not_contact фиксируются до release владельцем живого слота в authoritative store. Не удалять автоматически и не переопределять новым consent/import; недоступность persistence блокирует следующие контакты до сверки. Поздний opt-out отменяет право будущего допуска, даже если исторический offline assignment был eligible.

## Crash/recovery matrix
| Fault | Требуемый результат будущего admission |
|---|---|
| До commit | Нет admission, slot, reserve или outbox |
| После commit до dispatch | Durable intent, повтор по ключу не создаёт второй резерв |
| После dispatch до ack | Неопределённость; удержание reserve, сверка session/transport, без повторного вызова |
| Concurrent same identity/key | Один победитель, остальные replay/conflict |
| Concurrent different keys / budget exhausted | Сериализация/atomic CAS; сумма резервов не выше обоих потолков |
| Opt-out racing admission | Проверка внутри writer transaction; поздняя suppression блокирует последующие вызовы; остановка по live runbook |
| Crash during settlement | Идемпотентный CDR/event, без двойного списания или release |
| Studio unavailable / pin mismatch | Fail closed; никаких cross-DB atomicity claims |

## F11 fault scope
StudioDB BEGIN IMMEDIATE, immutable run/assignments, unique campaign identity, request_key/input_digest, audit в одной транзакции. Проверяем rollback, replay после reopen, concurrent same/different keys, бюджет и отсутствие частичных строк. Исторический результат replay не заменяет новую eligibility-проверку. Историческое назначение после suppression не даёт разрешения; выдаётся suppressed_now. В F11 нет реализации live reserve/recovery: соответствующие fault tests обязательны для отдельной миграции middleware и реального admission.

## Gate
F12 не входит в этот ADR. E-gate не снят. F17 требует F16, применимые E01–E03, юридическое и операторское разрешение, отдельные crash/reconciliation tests, фактические media/load/soak gates. До этого никакого live.
