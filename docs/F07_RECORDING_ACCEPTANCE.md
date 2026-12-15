# F07 — студия записи оригиналов: отчёт приёмки

Статус: F07a/b/c реализованы и предъявляются владельцу. F08 не начат. Ветка dev/voice-scenario-studio; база F06 18c00550389c82a417a6fa5aa21b8b644e8b6e95. Финальная полностью зелёная программная ревизия a966914451aee67bacbde46ad7a15f7382713329; промежуточная зелёная ревизия ab423abd9d6585183129a6c3b10335d8ec198757. Только офлайн, без звонков, ESL, STT/TTS и клиентских данных. Документ не даёт разрешения на коммерческое использование голосов.

## 1. Коммиты и CI

| Срез | SHA | Voice stability offline | Studio frontend |
|---|---|---|---|
| F07a — backend | 5f4375d3e57c370058b730f1f780fd8372a87229 | [49571971138](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49571971138) success | [49571971183](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49571971183) success |
| F07b — UI | 82db18cc31c374cf2294be0b5e3d5599fb37a2b1 | [49572611705](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49572611705) success | [49572611868](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49572611868) success |
| F07c — первые тесты | 697e3e4650fe0309e9d9dd062b73057ecdaac016 | [49573281123](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49573281123) failure | [49573281172](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49573281172) failure |
| F07c — test IDs, согласие, storage bounds | efe824cefb44498f8444afcd1b9f60f5408957f0 | [49574265692](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49574265692) success | [49574259849](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49574259849) failure |
| F07c — полный Chromium | d2ff43762162b1a01743dba40230298916b518bd | [49575514606](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49575514606) success | [49575514886](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49575514886) failure |
| F07c — WebM cluster boundaries | bf5f5cf006115cca16634a48d908321d1946a320 | [49577270477](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49577270477) success | [49577270338](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49577270338) failure |
| F07c — Studio DB lifecycle | ab423abd9d6585183129a6c3b10335d8ec198757 | [49578750351](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49578750351) success | [49578750326](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49578750326) success |
| F07c — SQLite advisory locks | a966914451aee67bacbde46ad7a15f7382713329 | [49579955019](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49579955019) success | [49579955021](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49579955021) success |

Подтверждённый ab423ab:

| Job | ID | Результат |
|---|---|---|
| chromium-linux | 152663989236 | success, 14/14 E2E (1 минута); F06 8.2 s, F07 12.5 s |
| legacy-collection | 152663989277 | success, 744 collected, 584 integration/e2e passed (21 warnings), 160 unit passed |
| windows-smoke | 152663989118 | success, 113 F passed (1 warning) |
| windows-b06 | 152663989759 | success, 113 F passed (1 warning) |
| offline | 152663988727 | success |
| d06-long | 152663991726 | штатно skipped |

744 = 631 исторический baseline D06 + 113 Studio F, из них 91 до F07 + 22 F07. Browser E2E отдельно.

Итоговая подтверждённая программная ревизия a966914:

| Job | ID | Фактический результат |
|---|---|---|
| chromium-linux | 152668298850 | success; 14/14 E2E (54.2 s); F06 6.7 s, F07 11.4 s |
| legacy-collection | 152668300178 | success; 745 collected, 585 integration/e2e passed (21 warnings), 160 unit passed |
| windows-smoke | 152668300648 | success; 114 F passed (1 warning) |
| windows-b06 | 152668300879 | success; 114 F passed (1 warning) |
| offline | 152668300898 | success |
| d06-long | 152668303399 | штатно skipped |

745 = 631 baseline + 114 Studio F (91 предыдущих + 23 F07). Оба финальных CI success; все четыре обязательных Python jobs завершены. Независимый локальный Windows-прогон владельца: 19 F07 на efe824c и 21 на bf5f5cf; финальные 23 F07 подтверждены CI, не приписываются прежнему локальному прогону.

Документационный коммит имеет собственный push CI; результат не переносится автоматически с программного SHA.

## 2. F07a: запись, назначение, согласие

Forward migration 6 добавляет voice_consents, recording_assignments, recording_originals, ограничения и триггеры неизменяемости; используется существующая audio_assets. Предыдущие миграции не переписывались; тест F06 upgrade сохраняет явную целевую v5, новый тест v5→v6 проверяет backup и повторную инициализацию.

Назначение привязано к утверждённой версии сценария, ID реплики и назначенному пользователю. Только owner/admin назначают и подтверждают согласие. Dictor видит собственную очередь, без контактов, документов согласия и чужих реплик. Manager не получает права записи. Owner/admin читают оригиналы своего org, но не могут загружать от имени назначенного другого человека. Запись разрешена только назначенному диктору при действующем согласии именно для его профиля. Реквизиты документа, дата, срок действия, явное подтверждение и actor записываются с CAS expected_version; история immutable. Профиль нельзя перепривязать другому человеку после первой фиксации согласия. Отзыв/истечение/неактивный участник блокируют новые загрузки. Существующие оригиналы сохраняются как доказательство, не как разрешение на использование. Сфера studio_offline_recording, не live/коммерческий синтез. Проверка подлинности документа — ответственность владельца; документ сам не загружается.

API prefix /studio/api/v1:
- GET /recording/people, /recording/versions, /recording/versions/{id}/utterances — scoped управление назначениями;
- GET/POST /recording/profiles/{id}/consent, POST /recording/profiles/{id}/revoke — состояние, согласие, отзыв;
- GET/POST /recording/assignments — очередь/назначение;
- POST /audio/assets?assignment_id=…&idempotency_key=… — bounded raw body, не multipart;
- GET /audio/assets?assignment_id=… — список оригиналов конкретной назначенной реплики с pagination;
- GET /audio/assets/{id}, GET /audio/assets/{id}/original — scoped metadata/bytes.
Мутации сессия + CSRF/rate limits F02; повтор ключа с теми же байтами и назначением возвращает тот же asset, конфликт содержимого 409. Проверка полномочий до приёма body и повторно при записи после чтения. Чужой org/чужая реплика 404, запрещённая роль/нет согласия 403, malformed 422, размер 413, quota/rate 429. Никаких внешних URL загрузки.

## 3. Приватное хранение

Каталог STUDIO_DB_PATH.audio, отдельный от защищённых БД, UUID.original без пользовательских имён, private_parent/private_fd, POSIX 0700/0600, запрет symlink/hardlink/необычных файлов. Оригинальные байты записываются эксклюзивно, fsync файла и на POSIX каталога/родителя перед DB commit. SHA-256, size, duration_ms, media_type, text_digest, профиль, назначение, версия согласия; QC pending, PCM отсутствует. Повторная сохранённая запись создаёт новый asset. Metadata не выдаёт storage_key. Чтение проверяет размер и хеш; missing/corrupt → fail closed. No-store, nosniff; локальное чтение через API. Лимиты 20 MiB, 60 s; 512 MiB/5000 файлов на каталог StudioDB; ограничение параллельного upload на экземпляр приложения. На Windows ACL deployment не утверждается. При падении между записью файла и commit возможен orphan; не выдаётся API, учитывается в квоте. Автоматическое recovery/очистка, retention и резервирование аудиофайлов не реализованы; F08 не начат.

## 4. Форматы и воспроизведённый дефект Chromium

WAV: RIFF/WAVE PCM16, 1–2 канала, 8–96 kHz, размер RIFF и chunks, fmt/align/byte_rate/целые frames, длительность. WebM: EBML DocType webm, один audio track A_OPUS, OpusHead, SimpleBlock без lacing, ограниченная структура, packet TOC/framing/duration; проверка timestamp, max duration и границ элементов. Не доверяет Content-Type. Не вызывает FFmpeg/внешние процессы и не декодирует аудио; не является полной поддержкой всех Matroska/WebM контейнеров. Ogg/MP3, PCM8, иные кодеки, lacing и неизвестные варианты отклоняются. Не обещает распознать повреждение закодированного звука с корректной структурой. Для streaming-контейнера без объявленной длины обрыв на полной границе пакета неотличим от корректного EOF; усечённый объявленный элемент отклоняется.

d2ff437 (frontend 49575514886) решил проблему захвата: полный Chromium channel:chromium, реальный getUserMedia и MediaRecorder с fake device, запись и preview/перезапись прошли. Upload 422 выявил дефект парсера. Из trace артефакта [16898356117](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49575514886/artifacts/16898356117) извлечены два полных WebM из blob resources (HTTP body в trace отсутствовал). Оба 22273 bytes, Opus mono 48000 Hz, 1860 ms по парсеру:
- c6e2a11b34bf749a9bbb759e8be9d2d7532d4ddc.weba SHA-256 47ce5b6e69bdf4cdd6861fbafcd981cfed9783cf88c6e86b4a93a8eb18a9b8c2;
- f84bbb52006dc280292dd4d538e183107508e441.weba SHA-256 9bbc2403cf1329c9212bbee08b9ceb2e4abfe3a03281c60abc0878d29a5a7d9f.

Причина: Chromium выдаёт Segment и несколько Cluster с unknown size, предыдущий алгоритм считал первый Cluster до EOF и отклонял следующий Cluster как дочерний. bf5f5cf добавляет segment_elements: проход по EBML element boundaries, завершение unknown Cluster перед следующим segment-level ID, без поиска сигнатуры в compressed payload. Не ослабляет проверку TOC, размер и длительность. Локальное воспроизведение прежнего/исправленного алгоритмов на обоих полных файлах: старый отказ, новый audio/webm 1860 ms, удаление последнего байта отказ. В pytest добавлен точный 289-byte prefix на полной границе SimpleBlock с двумя unknown clusters, ожидаемая длительность 480 ms, SHA-256 3d0cdb8f2b8392dacd16fbbd7309fb0a0155b67da67e915ac401dacbda62c703; дополнительные malformed и late timestamp. Сохранены прежние negative cases. F07 E2E на bf5f5cf success (13.7 s), полный frontend run красный из-за отдельного F06 HTTP 503 storage_unavailable.

ab423ab: trace показал HTTP 503 storage_unavailable при validate карточки F06 за 17.137 ms (request_id ed92584b-3b6e-4aec-ac28-67693b5abe6a) одновременно с GET списка/версий; не 429, не медленный ответ. Точное исключение старого лога неизвестно. Устранён риск конкурентной проверки SQLite sidecar при lifecycle open/close: RLock внутри экземпляра StudioDB охватывает synchronous connection и initialize, без снятия private path/inode checks; без await в transaction. Добавлен тест конкурентных чтений/записей и безопасный лог exception class/request_id без содержимого. Локальный эксперимент на временной SQLite WAL: независимый процесс получает SQLITE_BUSY при BEGIN IMMEDIATE в родителе, затем raw open/close DB/WAL/SHM в родителе снимает блокировку; после lstat вместо raw open/close и чтения committed snapshot блокировка сохраняется. a966914 сохраняет живые POSIX SQLite advisory locks: _check_sqlite_files использует lstat вместо open/close DB и sidecars в доверенном приватном каталоге; тип, число ссылок, uid/mode проверяются, обязательная БД должна существовать. Независимый subprocess проверяет, что BEGIN IMMEDIATE остаётся locked при _checked и nested reader, затем acquired после commit. F06 E2E дополнен явной проверкой HTTP 200, exact digest/revision, valid=true, issues=[] и прежнего UI success. Серверный лог дополнен sqlite_errorcode без текста исключения. Таймауты и rate limits не ослаблены. Не доказательство первопричины конкретного 503; не поддержка многопроцессного/многоэкземплярного доступа. D06 core не изменён.

## 5. F07b: браузер

Раздел «Студия записи», выбор утверждённой версии/диктора/реплики, статус согласия. Выбор заблокирован до завершения загрузки данных профиля (устранена гонка сброса диктора). Назначенный диктор видит текст, начинает запись явной кнопкой, запрашивается разрешение микрофона; MediaRecorder WebM/Opus, локальное blob preview, stop, rerecord, import WAV/WebM. Удаление локального кандидата/уход с несохранённым вводом, очистка tracks/timers/object URLs. Локальный preview не отправляется до явного Save, повтор передачи использует тот же idempotency key. Честные ошибки permission/device/codec/size/API и безопасная диагностика стадии запуска. Лимит записи по таймеру с запасом, серверная проверка длительности независимо. Список оригиналов, прослушивание защищённого серверного файла, SHA-256 и QC pending. Только same-origin API. Не реализованы waveform, trimming, normalizing, voice identity/ASR matching.

## 6. F07c: тестирование

tests/integration/test_f07_recording.py — 23 cases на финальном a966914 (22 на ab423ab и дополнительный lock-probe): допустимые контейнеры, 14 malformed inputs с короткими test IDs (исправление Windows collection), consent/RBAC/cross-org, CSRF, size, idempotency, actual signature versus MIME, SHA-256/permissions/readback, corruption/missing, immutable metadata, revocation, quota/rate, migration v5→v6, реальный Chromium prefix и truncated block/cluster payload/late timestamp, concurrent DB lifecycle, межпроцессная проверка advisory lock. Все 631 baseline + 91 предыдущий F сохранены.

frontend/voice-studio/e2e/recording.spec.ts — настоящий API, временная БД, синтетические owner/dictor, approved scenario через F05/F04. Owner назначает реплику, dictor видит блокировку без согласия. Owner подтверждает учебный документ, диктор обновляет очередь. Полный Chromium (channel chromium) с --use-fake-device-for-media-stream и grantPermissions microphone; без подмены getUserMedia/MediaRecorder. Проверка настоящего capture, воспроизведения audio, изменения playback currentTime, rerecord, отсутствия upload до Save. Второй фактический blob прикрепляется к тестовому отчёту как chromium-original.webm; API 201, metadata SHA-256/size совпадают, GET /original побайтово равен browser blob. Импорт синтетического WAV 500 ms, оба оригинала в истории, QC pending. Реальный запрет Chromium permissions через CDP, ошибка в UI, третий asset не создан. Без retries/skip, без глобального fake UI permission bypass. Только синтетическая аудиозапись.

## 7. Скриншоты и артефакты

[Артефакт ab423ab 16898928469](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49578750326/artifacts/16898928469), 5415273 bytes; [артефакт a966914 16899802975](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49579955021/artifacts/16899802975), 5423447 bytes. Оба скачаны, пять PNG в каждом. Визуально проверена композиция финального a966914: pending consent, owner approval, local preview, два originals, permission denied. Из test-results/recording-real-browser-cap-135d7-mport-and-denied-permission:

| PNG | Размер | Экран |
|---|---|---|
| 01-consent-required.png | 1440×1113 | Диктор, запрет записи без согласия |
| 02-assignment-consent.png | 1440×1400 | Назначение, подтверждённый учебный документ |
| 03-local-preview.png | 1440×1414 | Запись, предпрослушивание, перезапись, не отправлено |
| 04-originals.png | 1440×1488 | Два оригинала, WAV и WebM, QC pending |
| 05-permission-denied.png | 1440×1563 | Отказ доступа к микрофону, сохранённые оригиналы не изменены |

Фактический synthetic chromium-original.webm в ab423ab: playwright-report/data/63c1160f4e92a711cf3c14f71adcdd8a27b50047.webm, 21955 bytes, SHA-256 b545dd7bc7f04561b7837596ecd432796fb9f43ea71fba01ead2f92d02bfb2a3. В a966914: playwright-report/data/6bb8d760ad064c3ca69b69f9a706202d3e047d0f.webm, 22273 bytes, SHA-256 71d6ec5376de1c19edcd11443362c79b80874018793b8806b9c1503f0c16a788. Артефакты могут истечь по политике хранения GitHub. Не сохранять реальные голоса в публичных CI artifacts. Синтетические данные и документ не представляют реальное согласие.

## 8. Воспроизведение и границы

Python 3.12, requirements-test.txt, отдельная Studio DB, штатный initialize. Из корня:
```sh
python -m pytest -q tests/integration/test_f07_recording.py
python -m pytest --collect-only -q tests/unit tests/integration tests/e2e
```
Frontend из frontend/voice-studio, lockfile, Node 22.16.0/npm 10.9.2:
```sh
npm ci
npm run build
npx playwright install --with-deps chromium
npm test
```
Linux Ubuntu 24.04 Chromium. Windows Python gates; Windows Chromium отдельно не проверялся. Реальные физические микрофоны, другие браузеры/контейнеры, Safari/iOS, мобильная запись, полномасштабный WCAG и performance/load, внешние LLM, реальное согласие и многоэкземплярная эксплуатация не проверены. F08 — полное декодирование/QC/PCM/manifest/recovery — не начат. Никаких live/ESL/STT/TTS, телефонии или коммерческой публикации. main и dev/voice-stability не изменялись. Следующий этап только по отдельной команде владельца.
