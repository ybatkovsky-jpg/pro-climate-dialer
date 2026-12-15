# F11 — кампании и офлайн-назначения: отчёт приёмки

Ветка `dev/voice-scenario-studio`. Программный HEAD `32728b5116ad21ae5ac0410a61899ec6eab6382a`. F10 закрыт владельцем; F11a Windows 28 passed, F11b принят владельцем, Windows 4 passed. Итоговый Studio frontend success. Main gate на программном HEAD при подготовке: in_progress. F11 предъявляется к итоговой приёмке, но не закрывается до зелёных итоговых CI и решения владельца. Документационный коммит имеет отдельные CI; его SHA и run ID не могут быть записаны заранее.

Основания: [F01](F01_ARCHITECTURE_AND_CONTRACTS.md) §11/§15, [F10](F10_SIMULATION_ACCEPTANCE.md), [F11 authoritative admission ADR](F11_AUTHORITATIVE_ADMISSION.md).

## 1. Коммиты и CI

Main gate — Voice stability offline, не merge в main. Статусы проверены через GitHub Actions при подготовке отчёта.

| Срез | SHA | Main gate | Studio frontend |
|---|---|---|---|
| Миграция v9 | [191f749](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/191f749) | [49630508706](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49630508706) success | [49630508762](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49630508762) success |
| Домен | [edff0ee](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/edff0ee) | [49632869939](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49632869939) success | [49632869927](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49632869927) success |
| API | [6a90afa](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/6a90afa) | [49632943642](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49632943642) failure | [49632943675](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49632943675) success |
| Mount | [6971ad6](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/6971ad6) | [49632979281](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49632979281) success | [49632979243](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49632979243) success |
| Базовые тесты | [88cc81e](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/88cc81e) | [49634735579](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49634735579) success | [49634735467](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49634735467) success |
| Расширенные тесты | [07aebbc](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/07aebbc) | [49634850047](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49634850047) success | [49634850006](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49634850006) success |
| ADR | [2473698](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/2473698) | [49636578667](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49636578667) success | [49636578945](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49636578945) success |
| Fault tests | [a4dc06d](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/a4dc06d) | [49636652777](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49636652777) success | [49636652735](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49636652735) success |
| UI | [b36ed92](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/b36ed92) | [49637888800](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49637888800) success | [49637888939](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49637888939) failure |
| App | [ef4ea11](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/ef4ea11) | [49637939773](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49637939773) success | [49637939850](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49637939850) failure |
| JSX fix | [58f5cf3](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/58f5cf3) | [49638336431](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49638336431) success | [49638336793](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49638336793) success |
| E2E | [70a77bb](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/70a77bb) | [49639377983](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49639377983) success | [49639377931](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49639377931) failure |
| Dictor isolation | [5279a12](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/5279a12) | [49640290056](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49640290056) in_progress | [49640290050](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49640290050) failure |
| Exact queue scope | [32728b5](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/32728b5) | [49641310374](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49641310374) in_progress | [49641310264](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49641310264) success |

### Промежуточные ошибки
- 6a90afa: main 49632943642 failure в существующем offline unittest `DurableProviderSelectorTests.test_concurrent_selectors_only_one_wins`; другие обязательные jobs success. Последующий main 6971ad6 success; D06 не переписывался. Причина race отдельно не исследовалась.
- b36ed92 и ef4ea11: frontend failure; 49637939850 — TS1005/TS1381/TS17002 в Campaigns.tsx:54, лишняя закрывающая скобка в JSX. 58f5cf3 исправил её, оба gate success.
- 70a77bb: frontend 49639377931 failure, recording.spec.ts:48 strict-mode violation, две кнопки hello после создания F11 fixture для studio-recording-dictor. 5279a12 перевёл F11 на studio-dictor.
- 5279a12: frontend 49640290050 failure, recording.spec.ts:121; очередь владельца включает назначения обоих сценариев независимо от диктора.
- 32728b5: оба локатора (owner/dictor) ограничены точной строкой F07 Учебная запись, version, hello; без first/nth и ослабления assertions. Studio frontend 49641310264 success, включает новый campaigns.spec.ts и прежний recording.spec.ts.

## 2. F11a — Studio DB и API

[storage.py](../voice_studio/storage.py), [campaigns.py](../voice_studio/campaigns.py), [campaign_api.py](../voice_studio/campaign_api.py), [test_f11_campaigns.py](../tests/integration/test_f11_campaigns.py).

- Миграция v9 дополняет v1–v8; пять offline tables. Проверены backup v8, сохранение checksum, повторная инициализация, org-scope, FK только внутри Studio.
- Черновик: immutable version/graph/manifest pin, CAS revision+digest; после первого назначения черновик заморожен. Owner/Admin write, Manager read, Dictor denied. CSRF, авторизация внутри write transaction, аудит.
- Контакты: E.164 без угадывания страны, explicit_consent/requested_contact, evidence ref, UTC granted/expiry, purpose/scope. CSV/JSON; 1000 контактов на кампанию, CSV 256 KiB, 200 кампаний на org, 1000 runs на кампанию. Совпадающий импорт дедуплицируется, conflicting basis отклоняется. Юридическая достоверность evidence не устанавливается автоматически.
- Suppression на org/identity: opt_out/refusal/do_not_contact, без автоматического снятия. Историческое назначение после запрета остаётся исторической записью, suppressed_now показывает актуальный запрет.
- Eligibility: проверка публикации и актуального ready manifest, basis/expiry/purpose/scope, suppression, timezone-окно (весь плановый интервал), лимиты контактов/попыток/длительности/бюджета, дубликаты. Порядок контактов детерминирован по identity; возвращается первая причина отказа. Попытки в F11 означают количество плановых назначений, не реальные звонки; повторное назначение identity в одной кампании запрещено.
- Dry-run/assign: request_key и digest запроса, повтор возвращает исторический результат, конфликт 409. Run, assignments, audit атомарны. Бюджет integer micro-RUB, оценка не списание. Нет маршрута dispatch/originate. Новый assign заново проверяет eligibility, а не превращает старый dry-run в разрешение.

Локальные Windows результаты владельца: `python -m pytest tests/integration/test_f11_campaigns.py` — 28 passed (5m41s), 07aebbc. Не заявляется самостоятельный локальный прогон автора отчёта.

## 3. F11b — fault gates и authoritative design

[ADR](F11_AUTHORITATIVE_ADMISSION.md), [test_f11_faults.py](../tests/integration/test_f11_faults.py).

Локальный Windows результат владельца: `python -m pytest tests/integration/test_f11_faults.py` — 4 passed, a4dc06d. Не объединяется с F11a в вымышленный единый прогон.

Проверены независимые SQLite writers, одинаковый request_key, разные ключи при ограниченном бюджете, сбой после первой вставки назначения и rollback, reopen/replay, поздний opt-out и отсутствие двойного назначения. Сбой моделируется исключением, а не принудительным kill процесса. Тесты не проверяют реальную телефонию или резерв реального слота.

ADR определяет middleware DB единственным будущим authoritative store реального допуска, очереди, suppression, slot и global/campaign budget. Атомарный reserve/outbox, recovery и reconciliation, неизвестный результат сохраняет резерв, без слепого повторного originate. Нет cross-DB FK; immutable IDs/digests, fail closed. Реальная миграция и crash/reconciliation gates middleware отдельны от F11.

## 4. F11c — интерфейс и браузерный gate

[Campaigns.tsx](../frontend/voice-studio/src/Campaigns.tsx), [campaigns.spec.ts](../frontend/voice-studio/e2e/campaigns.spec.ts), [recording.spec.ts](../frontend/voice-studio/e2e/recording.spec.ts).

Русскоязычный раздел: список, create/patch с CAS, выбор опубликованной версии, timezone/окна/лимиты, форма/CSV, evidence/expiry, suppression, dry-run, явное подтверждение назначения, история и immutable assignments. Постоянное предупреждение «Только офлайн-план, звонки не выполняются». Manager только чтение; Dictor не видит раздел. Request key сохраняется при неуспешном запросе в рамках открытого компонента; не обещается persistence этого ключа после перезагрузки браузера.

Независимый Playwright test создаёт собственную публикацию через настоящий API с синтетическими WAV и QC, не требует выполнения recording.spec первым. Проверяет настоящий CAS 409 от конкурентного изменения, сохранение несохранённых полей и reload, CSV четырёх контактов, opt_out, dry-run, assignment, историю, блокировку редактирования, Manager read и API 403, Dictor no nav/API 403. Timeout теста 60s, прежние тесты не расширены и глобальный timeout не изменён. Ручная форма присутствует, но полный E2E импортирует CSV; не заявляется отдельный browser test формы.

Фактический результат: 4 контакта, 1 eligible, 3 отказа (basis_expired, suppressed, basis_scope_mismatch). Одно назначение +12025550101, 30 секунд, 100000 micro-RUB (0,10 ₽); два runs в истории. Никаких реальных финансовых операций.

## 5. Браузерные артефакты

[Успешный Studio frontend 49641310264](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49641310264), [studio-browser-49641310264](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49641310264/artifacts/16925484694), ID 16925484694, 10 071 341 bytes. Скачанный ZIP SHA-256 b3eb965e4597efe4738c5d4e77b1b6786fcac3fd7a23589f253c105e04b68162 совпадает с GitHub metadata. Скриншоты извлечены и визуально проверены, не перерисованы.

Путь в ZIP: `test-results/campaigns-F11-real-offline-2873e-ssignment-history-and-roles/`.

| PNG | Размер | SHA-256 |
|---|---|---|
| 13-f11-campaign-list.png | 1440 × 5793 | 03c87593f792cce4f0ba8b0a2d99ad83070675a6ae26b99e1961a5cb70206f16 |
| 14-f11-dry-run.png | 1440 × 6380 | 0435cc58e7237a708c1c73c14e15e7f9dd350aa22562786e43a0a71bd0b75745 |
| 15-f11-history-assignments.png | 1440 × 6570 | f170b72c756b96cddab19390e07a0bbf8dd42b1afe0c5267d62f26b9301b3e49 |

Артефакт хранится до 2027-03-15 согласно GitHub metadata; архив рекомендуется сохранить отдельно. PNG не добавлены бинарными файлами в репозиторий. JSON attachment задаётся тестом, отдельного файла с исходным именем в ZIP не обнаружено. Скриншоты показывают функциональный, но слишком длинный вертикальный интерфейс; UX-компоновка остаётся для последующего аудита F16, не заявляется безусловная визуальная готовность.

## 6. Границы и финальный gate

F12, live, ESL, originate, worker, D06 production composition не затронуты. F11 не снимает E-gate, не разрешает коммерческие звонки и не заменяет юридическую проверку основания. Реальный admission и его slot/budget/settlement crash tests не реализованы в F11. Программный browser gate success; main gate на момент подготовки in_progress. Итоговая приёмка требует подтверждения main и Studio frontend на программном и документационном SHA и явного решения владельца.
