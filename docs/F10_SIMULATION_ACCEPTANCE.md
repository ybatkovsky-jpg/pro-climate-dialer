# F10 — офлайн-публикация и симулятор: отчёт приёмки

Ветка `dev/voice-scenario-studio`. Программный HEAD: `7b072548e581089b6467b680406e981a3e7510f5`. F10a принят владельцем, F10b backend принят, исходные 15 интеграционных сценариев подтверждены владельцем на Windows. F10c browser gate completed/success. F10 предъявляется к итоговой приёмке, но не объявляется закрытым до проверки main gate программного и документационного HEAD и решения владельца. Документационный коммит имеет собственный CI.

Основание: [F01 архитектура](F01_ARCHITECTURE_AND_CONTRACTS.md), §9–10, §15; [F08](F08_RECORDING_ACCEPTANCE.md), [F09](F09_RUNTIME_ACCEPTANCE.md).

## 1. Коммиты и CI

Статусы получены через GitHub Actions при подготовке документа. Main gate = Voice stability offline, не merge в main. Статус in_progress означает, что результат ещё не подтверждён.

| Срез | SHA | Main gate | Studio frontend |
|---|---|---|---|
| F10a migration v8 | [6cc91da](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/6cc91da) | [49610422292](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49610422292) failure | [49610422228](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49610422228) success |
| F10a publication snapshot | [f6fd2e5](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/f6fd2e5) | [49610479148](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49610479148) failure | [49610479009](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49610479009) success |
| F10a publication API | [c00cf5e](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/c00cf5e) | [49610516425](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49610516425) failure | [49610516361](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49610516361) success |
| F10a migration regression | [faf7cae](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/faf7cae) | [49611888896](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49611888896) failure | [49611888809](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49611888809) success |
| F10a baseline RBAC/CSRF regression | [962671e](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/962671e) | [49611927113](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49611927113) success | [49611927150](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49611927150) failure |
| F10a reapproval guard | [f6986df](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/f6986df) | [49613315616](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49613315616) success | [49613315551](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49613315551) success |
| F10a publication integration | [ab7fe47](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/ab7fe47) | [49613384093](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49613384093) success | [49613384203](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49613384203) success |
| F10b pinned runtime loader | [f23f9b6](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/f23f9b6) | [49614252011](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49614252011) success | [49614251786](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49614251786) success |
| F10b simulator | [349562c](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/349562c) | [49614327188](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49614327188) success | [49614327070](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49614327070) success |
| F10b API/history | [8059c1d](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/8059c1d) | [49614387481](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49614387481) success | [49614387625](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49614387625) success |
| F10b API mount | [ab25201](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/ab25201) | [49614396306](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49614396306) success | [49614396363](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49614396363) success |
| F10b integration tests | [0378d31](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/0378d31) | [49617131151](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49617131151) success | [49617131215](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49617131215) success |
| F10c simulator UI | [cdd41e9](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/cdd41e9) | [49617259038](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49617259038) success | [49617259017](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49617259017) success |
| F10c App wiring | [b318034](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/b318034) | [49617307261](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49617307261) success | [49617307212](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49617307212) success |
| F10c leader navigation | [e1d8078](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/e1d8078) | [49617315319](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49617315319) success | [49617315344](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49617315344) success |
| F10c publish UI | [445031f](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/445031f) | [49618920277](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49618920277) success | [49618920301](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49618920301) failure |
| F10c Recording prop | [5749f99](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/5749f99) | [49619264644](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49619264644) success | [49619264615](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49619264615) failure |
| F10c App prop | [90e72a3](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/90e72a3) | [49619271748](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49619271748) success | [49619271506](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49619271506) success |
| F10c browser acceptance | [b15f672](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/b15f672) | [49620051692](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49620051692) success | [49620051932](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49620051932) failure |
| F10c per-test timeout | [fc5c659](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/fc5c659) | [49623658560](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49623658560) success | [49623658830](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49623658830) failure |
| F10c accessible labels | [7c199eb](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/7c199eb) | [49624845395](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49624845395) success | [49624845279](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49624845279) failure |
| F10c pinned browser dependencies | [1566d97](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/1566d97) | [49626244682](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49626244682) in_progress | [49626244699](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49626244699) success |
| F10b exact browser regression | [7b07254](https://github.com/ybatkovsky-jpg/pro-climate-dialer/commit/7b07254) | [49626295581](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49626295581) success | [49626295689](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49626295689) success |

### Промежуточные падения

- 6cc91da, f6fd2e5, c00cf5e, faf7cae: main failure. Для c00cf5e подтверждены устаревшие baseline-ожидания (миграция v8 вместо v7 и новый publish-offline вместо отсутствующего маршрута); faf7cae исправил миграционную часть, 962671e — контракт маршрута. Точные отдельные причины ранних запусков не реконструируются без их логов.
- 962671e: main success, frontend failure — по сообщению владельца apt 403 packages.microsoft.com при установке Chromium; последующие frontend gates success.
- 445031f: TypeScript — обязательный onSimulator не передан в Recording/AudioManifest. 5749f99 — промежуточный проп, 90e72a3 — полный проброс, frontend success.
- b15f672: E2E timeout 30s. fc5c659: индивидуальный лимит 60s без изменения глобального 30s; тест снова timeout. По скриншоту локализовано ожидание точного accessible label намерения; 7c199eb добавил явные aria-label для режима, намерения и confidence.
- 7c199eb: локаторы исправлены, текстовый прогон завершился; аудиопрогон с barge-in получил HTTP 500 internal_error (request_id 56b01941-c8b7-4022-9299-1e83bdd7b9be). В browser CI устанавливался requirements.txt без NumPy, тогда как pytest использовал requirements-test.txt с numpy/soxr. 1566d97 установил закреплённые test dependencies, pip check и проверку импорта NumPy. Browser gates на 1566d97 и 7b07254 зелёные. Исходный traceback не извлечён; устранение расхождения окружений и последующий успешный реальный audio E2E подтверждены.
- 7b07254 добавил регрессию точного браузерного payload; production runtime не переписывался, негативные проверки не ослаблены.

## 2. Windows и тестовые доказательства

Локальные результаты предоставлены владельцем, не заявляются как самостоятельный запуск автора документа:

- F10a: исправленные test_v6_v7 и test_cross_org_and_roles_and_csrf — 2 passed.
- F10a: `tests/integration/test_f10_publication.py` — 7 passed.
- F10b: `tests/integration/test_f10_simulation.py` — 15 passed до 7b07254.
- 7b07254: добавлен шестнадцатый сценарий `test_browser_russian_text_then_audio_barge_in`: exact Russian payload, confidence 1.0, text → audio в одной авторизованной сессии, barge-in второй реплики, проверка маршрута и истории. Отдельный локальный Windows-прогон нового теста владельцем ещё не подтверждён. Main gate на момент фиксации: success; успешный Playwright на том же SHA проверяет аналогичный payload через настоящий HTTP API.
- Не складываем результаты разных ревизий в один заявленный локальный прогон.

## 3. F10a — публикация

[publication.py](../voice_studio/publication.py), [recording_api.py](../voice_studio/recording_api.py), [storage.py](../voice_studio/storage.py), [test_f10_publication.py](../tests/integration/test_f10_publication.py).

- Миграция v8, org/version-scoped неизменяемая запись offline_publications; закреплены graph digest, manifest digest, manifest JSON с идентификаторами и хешами ассетов, actor, timestamp; запрет UPDATE/DELETE.
- POST /studio/api/v1/versions/{version_id}/publish-offline требует Owner/Admin, CSRF, утверждённую версию, expected_digest и expected_manifest_digest. Prepare не публикует.
- Первичная публикация разрешена только при ready manifest, полном QC-passed PCM и проверенной целостности оригиналов/PCM. Missing/changed/QC failure блокируют публикацию.
- Повтор с теми же digest возвращает существующую запись; конфликт digest — 409; повторное утверждение опубликованной версии запрещено. Рабочий черновик может изменяться, новая версия требует отдельного утверждения и публикации.
- GET publication и GET publications ограничены организацией и ролями; аудит успешной публикации. Идемпотентный повтор не создаёт вторую запись аудита. Повторный publish не является повторной проверкой здоровья всех файлов; симулятор заново проверяет весь pinned набор.

## 4. F10b — симулятор

[simulation.py](../voice_studio/simulation.py), [simulation_api.py](../voice_studio/simulation_api.py), [offline_recorded.py](../voice_studio/offline_recorded.py), [test_f10_simulation.py](../tests/integration/test_f10_simulation.py).

- POST /studio/api/v1/simulations; GET /studio/api/v1/simulations?org_id=... — история; Owner/Admin, CSRF на мутациях, повторная авторизация перед записью результата, ограничение двух параллельных запусков.
- Только опубликованная версия: pinned manifest вместо выбора новых аудиозаписей; предварительная проверка всех закреплённых клипов, повторная проверка перед playback. Отказ при missing/changed/QC/consent.
- Text: F09 router + RecordedResponsePlayer. Audio: синтетические PCM-кадры, scripted STT, F09 response port и существующий D06 duplex seam; никаких микрофонов и реальной телефонии.
- Намерение/confidence задаются явно; проверяются Say/Ask/End, fallback, opt_out/refusal/unsafe, лимит ходов F09 и входных реплик (30), ограниченное время прогона (до 30 s либо меньше по graph limits). Классификация не является независимым тестом качества LLM/STT.
- Трейс: узлы, причины переходов, utterance/asset/SHA-256, классификация и evidence, delivery, barge-in/flush, frames_out, outcome, terminal, termination. История сохраняет complete/failed результат и аудит. Повтор одинакового сценария проверяет детерминизм результата без сравнения UUID запусков.
- Script mismatch и технические отказы завершаются безопасно; неожиданные ошибки остаются ошибками API, не выдаются за успешный диалог. Никаких внешних действий при opt-out.

## 5. F10c — UI и browser evidence

[Simulator.tsx](../frontend/voice-studio/src/Simulator.tsx), [AudioLibrary.tsx](../frontend/voice-studio/src/AudioLibrary.tsx), [recording.spec.ts](../frontend/voice-studio/e2e/recording.spec.ts), [Studio frontend workflow](../.github/workflows/studio-frontend.yml).

- Русскоязычная публикация: текущий manifest, QC/readiness, явное подтверждение и CAS, 409, неизменяемый опубликованный снимок, переход в Симулятор.
- Симулятор Owner/Admin: выбор версии, до 30 реплик, намерение, confidence, режим text/audio, сценарный barge-in, маршрут и клипы, исход и история. Manager/Dictor не получают доступ к симуляции; диктор не видит публикацию.
- Кнопка «Остановить ожидание» отменяет клиентский HTTP-запрос, не является серверным cancel endpoint; завершение серверного прогона ограничено deadline, история может обновиться позже. E2E проверяет недоступность кнопки вне активного прогона, но не отдельную активную отмену ожидания.
- Playwright использует реальный Studio API и изолированную синтетическую БД, без подмены ответов. Полный F07–F10 путь: capture/import/QC → missing clip refusal → готовый manifest → explicit publish → идемпотентный повтор → UI text/audio → история, запреты для dictor. Индивидуальный timeout 60s; глобальный 30s сохранён.

Успешный [Studio frontend 49626295689](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49626295689), SHA 7b07254. Артефакт [studio-browser-49626295689](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49626295689/artifacts/16921426384), ID 16921426384, размер 8 161 453 bytes, SHA-256 архива по метаданным GitHub c60ff17c3f866eb688a0e66a6b9d95aafaa2d558e852541342ec7845e8dc0b41. Артефакт скачан, четыре PNG извлечены и хешированы. Скриншоты не перерисованы; хранятся в CI-архиве, не добавлены бинарными файлами в репозиторий.

Путь внутри ZIP: `test-results/recording-real-browser-cap-135d7-mport-and-denied-permission/`.

| Скриншот | Размер | SHA-256 |
|---|---|---|
| 09-f10-published.png | 1440 × 3488 | 3f798e05426df0674f82119ef39a49d3f09fc8531155c138522112643b967288 |
| 10-f10-text-dialogue.png | 1440 × 2488 | 946723a07720939a60cc2c3ccf83c214ca7d92dd003dd7e6b05628f40d541730 |
| 11-f10-audio-barge-in.png | 1440 × 2552 | fc09777637ceafa8eaa7eb074e88164165d0d3c5d42dcc0458847dc2bcb0af9c |
| 12-f10-history.png | 1440 × 2638 | f54967e90de79e2d7a45f3c602d62a0dfc5be0326b0a2ddbc320f8cc104e082c |

Browser audio screenshot визуально подтверждает терминальное состояние needs_review, hello/question delivered, need interrupted, review delivered, Barge-in 1 / Flush 1. Browser spec проверяет pinned asset IDs и hashes на полном текстовом маршруте и открытие ранее сохранённого результата. JSON-доказательство прикрепляется тестом к Playwright report (f10-publication-simulation.json). Срок хранения артефакта по GitHub metadata — до 2027-03-15; для долгосрочного хранения архив следует сохранить отдельно.

## 6. Границы и финальный gate

F11 не начат. Live admission, ESL, outbound calls, production composition, CRM side effects и акустическая проверка реального разговора не входят в F10. F09 legacy path сохранён; F10 не является разрешением на коммерческую эксплуатацию. Аудиорежим использует синтетический вход, scripted STT и реальное проигрывание закреплённых PCM в offline sink, не физический динамик.

Программный browser gate: success; main gate на 7b07254 при подготовке: success. Для закрытия F10 необходимы подтверждённые итоговые main и Studio frontend CI на документационном коммите и явная приёмка владельца. Никаких будущих run ID не заявляется заранее.
