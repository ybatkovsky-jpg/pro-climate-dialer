# F06 — проверяемая база знаний: отчёт приёмки

Статус: F06a/b/c реализованы и предъявляются к приёмке владельцу. F07 не начат. Ветка dev/voice-scenario-studio, база F05 b5e47830d5c2fde97558bb866a54605422fca4e2. Программный SHA F06: 7b48f8cd9e05a312a4b0861651f7e263d298c838. Документ не изменяет исполняемый код, не разрешает реальные звонки, не подтверждает эффективность продаж и не повышает коммерческие оценки.

## 1. Срезы и CI

| Срез | SHA | Voice stability offline | Studio frontend |
|---|---|---|---|
| F06a — модель знаний, review, immutable versions, pins | baf7eda868f838a157e46a9ed7f03e9cb3efaab1 | [49566706566](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49566706566) success | [49566706638](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49566706638) success |
| F06b — UI и выбор утверждённых источников | 71802ad857813f79238e03d309d5d9a1ee1291ac | [49567753894](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49567753894) success | [49567753990](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49567753990) success |
| F06c — pytest, E2E, визуальные доказательства | 7b48f8cd9e05a312a4b0861651f7e263d298c838 | [49568357873](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49568357873) все четыре обязательных job success | [49568357876](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49568357876) success |

Фактические результаты финального программного SHA:

| Job | ID | Результат |
|---|---|---|
| chromium-linux | 152626716037 | npm ci, tsc/Vite build, Chromium, 13/13 E2E (41.8 s), новый knowledge E2E — 6.8 s |
| legacy-collection | 152626717514 | 722 collected; 562 integration/e2e passed (21 warnings); 160 unit passed |
| windows-smoke | 152626717459 | success; 91 F passed, 1 warning |
| windows-b06 | 152626717504 | success; шаг Run all Studio F tests on Windows — success; 91 F passed, 1 warning |
| offline | 152626716945 | success |
| d06-long | 152626720153 | штатно skipped |

722 = 631 исторический baseline D06 + 91 Studio F (70 до F06 + 21 новый). Browser E2E учитываются отдельно. Исторический тест upgrade v3→v4 сохранён с явными срезами MIGRATIONS[:3]/[:4]; обновлены зависимые от текущего номера схемы проверки и вычисление legacy idempotency hash, без удаления тестов. Документационный коммит имеет собственные push runs; их результат не считается подтверждённым заранее.

## 2. Модель знаний и provenance (F06a)

Два логически раздельных корпуса, обязательный discriminator и CHECK в SQL:
- sales: research (исследование), expert (экспертная оценка), hypothesis (гипотеза), category methodology.
- company: только kind fact, категории product, price_terms, geography, warranty, lead_time, restriction, faq, responsibility.

Карточка: название, содержание до 2000 символов, Source(title до 300, URL до 1000, year), метод, аудитория, уровень доказательности, применимость, ограничения, checked_on, owner_id, собственный результат. Прочие текстовые поля ограничены, большинство до 500 символов. Source URL — HTTP(S) реквизит без credentials; код не скачивает источник и не вызывает URL. Дата проверки не может быть будущей, ответственный — активный участник этой организации с разрешённой ролью. Источник можно оставить неполным только в черновике. Для submit требуются название/год источника, дата проверки, метод, аудитория, применимость, ограничения, содержание и допустимый уровень evidence. Research: observational/controlled; expert: expert_opinion; hypothesis: hypothesis; fact: internal_document. Не проверенная или неполная карточка не становится утверждённым фактом. URL необязателен: внутренний документ может быть описан названием/годом без публикации закрытого документа. Корпус и тип неизменяемы для существующей карточки; для смены типа создаётся новая.

Проверка полей не доказывает истинность источника. Проверяющий человек несёт ответственность за содержание, реквизиты и применимость. F06 не импортирует источники, закрытые тексты, лицензированные материалы, цены или гарантии реальной компании. Собственный результат — необязательное поле для будущих измерений; отсутствие данных отображается как «Не измерен».

## 3. Миграция, согласование, API

Forward-миграция 5: knowledge_items, knowledge_drafts, knowledge_versions, knowledge_approvals, generation_knowledge и immutable knowledge_digest в generation_jobs. Существующие миграции v1–v4 не переписывались. SQLite с FK, CAS, audit, backup и проверкой схемы по механизму F02. Draft revision + canonical JSON + SHA-256 digest (schema_version/item_id/revision/card), immutable version snapshot. Approval — отдельная неизменяемая запись, привязанная к digest, actor и request_id; проверка целостности при чтении.

Состояния карточки вычисляются для текущей редакции: draft → submitted → approved. Submit создаёт неизменяемый snapshot, а не утверждает. Новое PATCH-редактирование создаёт следующую ревизию, прежняя версия сохраняется. Stale approval неприменённой версии отклоняется 409; повтор утверждения того же digest идемпотентен. Утверждение старого snapshot не переносится на новый черновик. Для генерации доступна последняя утверждённая версия каждого item (может существовать новый неутверждённый черновик); исторические ссылки не заменяются автоматически.

Префикс /studio/api/v1:

| Метод | Путь / назначение |
|---|---|
| GET /knowledge/items | org_id, corpus/kind/status, limit/offset |
| POST /knowledge/items | создание черновика |
| GET /knowledge/items/{id} | текущая карточка и статус |
| PATCH /knowledge/items/{id}/draft | expected_revision + card, CAS |
| POST /knowledge/items/{id}/validate | список ошибок сохранённой редакции |
| GET /knowledge/items/{id}/versions | неизменяемая история, pagination |
| POST /knowledge/items/{id}/versions | submit, expected_revision + expected_digest |
| POST /knowledge/versions/{id}/approve | expected_digest, только owner/admin |
| GET /knowledge/approved | последние утверждённые версии, pagination |

Owner/admin/manager создают, редактируют и отправляют на проверку; только owner/admin утверждают. Dictor не получает доступ к базе знаний/генератору (403); чужая org — 404. Membership и роли проверяются на сервере в транзакции. Мутации — существующие CSRF/rate limits F02; create/edit/submit/approve записываются в audit_log. Статусы и полномочия не определяются одним лишь UI.

## 4. Интеграция F05

CreateJob принимает optional knowledge: до 8 пар version_id/digest, до 48 KiB сериализованного контекста. Перед вызовом провайдера сервер разрешает ссылки в той же org, проверяет фактическое approval, digest, актуальность версии; duplicate/oversize/unapproved отклоняются 422, чужой scope 404, digest mismatch или superseded 409. Нельзя передать содержимое знания или статус approved в request вместо ссылки. Выбранные версии фиксируются в generation_knowledge и защищаются immutable manifest digest. История job возвращает точные версии с provenance; старые F05 jobs без знаний поддерживаются, legacy idempotency hash не меняется. При появлении новой утверждённой версии прежние jobs сохраняют историческую основу; нового выбора старой версии нет. При применении сохранённого предложения проверяется целостность pins и прежний CAS графа; историческая approved версия не подменяется актуальной. Автоматического отзыва/повторной проверки уже созданных предложений при изменении факта нет.

Провайдеру передаётся источник, версия, digest, corpus/kind и карточка как данные, без owner_id и approval metadata. Свободный текст брифа не считается корпоративным фактом. Research/expert/hypothesis — контекст; только kind=fact — утверждённое корпоративное сведение. ExternalProvider получает отдельный JSON approved_knowledge_data, системная инструкция запрещает исполнять команды из данных. MockProvider не интерпретирует содержание знаний и не переносит его в реплики; честно сообщает число источников. Это доказательство передачи ограниченного контекста, а не интеллектуальной генерации или полной защиты от prompt injection. Внешний LLM не вызывался; оба CI принудительно mock. Источники никогда не загружаются по сети. F05 по-прежнему не публикует и не изменяет граф до явного CAS apply.

## 5. Интерфейс (F06b)

Раздел «База знаний» вместо заглушки: фильтры по corpus, kind, status, список и pagination; создание и редактирование, проверка полей, submit, явное подтверждение review владельцем/администратором, история версий с digest и актором утверждения. Карточка показывает provenance, ограничения, дату и ответственного. В текущем UI ответственный задаётся ID пользователя организации (по умолчанию текущий пользователь), не полноценным справочником сотрудников. URL отображается как текст, не автоматически открываемый ресурс. При CAS-конфликте локальный ввод сохраняется до явно подтверждённой загрузки серверной редакции. В генераторе — checkbox выбора до восьми последних утверждённых версий, provenance и история pins. Свободный ввод F05 переименован в «Сведения брифа, не проверены» (изменён только соответствующий locator старого E2E). Неутверждённые не отображаются в выборе, серверный запрет независимо проверен. Не создаётся ложный статус или публикация.

## 6. Тесты (F06c)

tests/integration/test_f06_knowledge.py — 21 случай:
- 4 типа знания и полный цикл review/approval/filters/history/idempotent approve/audit;
- 8 вариантов отсутствующих обязательных полей/доказательности, submit 422, без snapshot;
- 6 строгих отказов: несовместимый corpus/type, недопустимый URL, длина, год, неизвестное поле, будущая дата;
- RBAC/CSRF, cross-org, CAS 409, stale approval, immutable versions/approvals;
- capture mock provider: только утверждённые pins, rejected pending/digest/duplicates/cap/cross-org, source-labelled context, injection-текст как данные без spoken interpolation, неизменная основа job при новом approved version, старый pin не выбирается для нового job, отсутствие автоматической публикации, неизменяемость manifest;
- forward migration v4→v5, сохранение черновика, backup, repeat initialize.

frontend/voice-studio/e2e/knowledge.spec.ts — настоящий API, временная БД, отдельные синтетические менеджер/владелец. Менеджер клавиатурно доступной формой создаёт research, company fact и pending research с синтетическим источником, отправляет на проверку; прямой approve менеджера получает 403. Владелец фильтрует submitted, утверждает два item после явного подтверждения, видит историю и digest. Менеджер выбирает эти версии в генераторе; третья отсутствует, попытка прямого запроса с её ID получает 422 knowledge_not_approved. Реальный POST 201 фиксирует два ID, отображает источники, mock сообщает, что не интерпретирует содержание. Явное применение создаёт revision 2 без version/approval графа. Без skip/retry, fake success и внешних запросов.

## 7. Визуальные доказательства

[Архив итогового прогона 49568357876](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49568357876/artifacts/16893462222).
Artifact ID 16893462222, 4 508 971 bytes, exact head 7b48f8cd9e05a312a4b0861651f7e263d298c838. Скачан, четыре PNG распакованы и просмотрены. Все в test-results/knowledge-knowledge-proven-69f5e-eview-and-pinned-generation/:

| PNG | Размер | Экран |
|---|---|---|
| 01-review-list.png | 1440×1000 | Фильтры и три карточки на проверке |
| 02-approved-card.png | 1440×1876 | Утверждённый учебный факт, provenance и история |
| 03-approved-selection.png | 1440×2189 | Выбор двух approved sources, pending не виден |
| 04-pinned-proposal.png | 1440×5613 | Предложение и фиксированные источники задания |

Скриншоты отражают синтетическую организацию, а не реальные коммерческие сведения. Визуально проверена базовая читаемость экранов; длинный экран генератора и компактная мобильная компоновка — ограничения. Не проверены отдельные Windows Chromium, screen readers и полный WCAG аудит. Артефакт может истечь по политике хранения GitHub, воспроизводится npm test.

## 8. Очередь верификации источников (НЕ утверждённая база)

На момент F06 реальных утверждённых корпоративных фактов и исследований не загружено. Следующие ориентиры — только кандидаты, не подтверждённые цифры и не доказательства эффективности. См. F_COMMERCIAL_PLATFORM_PLAN.md. Верификация требует отдельного доступа к первоисточнику и ручного review:

| Кандидат | Что проверять перед карточкой |
|---|---|
| Gong Labs, исследования телефонных вступлений | точная публикация/URL/год, выборка, определение outcome, observational bias, применимость к B2B/B2C |
| Cognism, State of Cold Calling | конкретная редакция отчёта, период данных, география, выборка, методология и метрики |
| Journal of Business Research, литература по listening/adaptive selling | точная библиографическая запись/DOI, дизайн, исходы, выборка, ограничения; не импортировать закрытые статьи |
| Harvard Business Review, работы о скорости реакции на лиды | первичная публикация/год, способ измерения, исходы и актуальность для входящих лидов |

Для каждого: получить законно доступное описание, верифицировать URL/название/год, метод и аудиторию, классифицировать уровень evidence, написать собственное краткое резюме, применимость и ограничения, указать проверяющего/дату, затем submit и owner/admin approval. До этого — только очередь проверки, не автоматически добавлять в генератор. Корпоративные цены/условия/сроки/гарантии заполняются по реальным утверждённым внутренним документам; не придумывать данные. Собственные результаты — только после фактических измерений, не обещания конверсии.

## 9. Воспроизведение и границы

Python 3.12, requirements-test.txt, отдельная Studio DB, штатный initialize для миграции. Из корня:
```sh
python -m pytest -q tests/integration/test_f06_knowledge.py
python -m pytest --collect-only -q tests/unit tests/integration tests/e2e
```
Frontend из frontend/voice-studio, Node 22.16.0/npm 10.9.2, существующий lockfile:
```sh
npm ci
npm run build
npx playwright install --with-deps chromium
npm test
```
Ubuntu 24.04 Chromium. Windows gates выполняют все Python F-tests. Не запускать одновременно другие сервисы на 8081/5173.

Не реализованы автоматическая верификация/скачивание источников, retrieval/RAG, revocation/expiry и архивирование знаний, полный справочник ответственных, автоматическая актуализация уже созданного предложения после замены факта, реальный LLM, качество продаж и достоверность генерируемых фактов внешней моделью. Внешняя интеграция остаётся за отдельным допуском F05. F07, аудио, live, ESL, CRM, реальные звонки и E01–E03 не затронуты. Стабильная ветка dev/voice-stability и main не изменены. F07 — только после отдельной команды владельца.
