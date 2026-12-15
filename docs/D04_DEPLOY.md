# D04 — развёртывание, диагностика и rollback (офлайн-процедура)

Процедура описывает проверяемый деплой и откат **в изолированной среде/на
стенде**. Production-состояние, боевые БД и реальные аккаунты она не меняет.
Реальный пилот и акустика — этап E (только оператор).

## Компоненты

| Что | Где |
| --- | --- |
| Preflight (read-only) | `python -m core.deploy_checks --state <db> --record-dir <dir>` |
| Диагностика (read-only) | `python -m scripts.deploy_diagnostics --state <db> --record-dir <dir>` |
| Бэкап SQLite + манифест | `python -m scripts.db_backup backup --state <db> --out <backup.sqlite>` |
| Проверка бэкапа | `python -m scripts.db_backup verify --backup <backup.sqlite>` |
| Репетиция восстановления | `python -m scripts.db_backup restore-verify --backup <backup.sqlite>` |
| Health / readiness | `GET /api/health`, `GET /api/ready` |

Все команды печатают JSON и возвращают ненулевой код при провале проверки.
Значения секретов, токенов, телефонов и транскриптов в отчёты не попадают:
в диагностике секреты представлены булевыми флагами присутствия.

## Процедура деплоя (изолированная среда)

1. **Preflight.** Остановить сервис и выполнить:
   `python -m core.deploy_checks --state <db> --record-dir <dir>`
   Проверки: Python >= 3.12; секреты `ESL_PASSWORD`, `API_KEY`, `YANDEX_API_KEY`
   заданы и не дефолтные; `ESL_HOST` — числовой loopback; БД существует и
   приватна (путь без симлинков, для POSIX — владелец и режим 0600, родитель
   0700), `PRAGMA integrity_check == ok`, присутствует обязательная схема
   (17 таблиц middleware: `calls`, `deals`, `messages`, `def_codes`,
   `crm_outbox`, `crm_recordings`, `contact_opt_out`, очередь, бюджет, `voice_*`,
   `recording_health` и др. — список в `core/deploy_checks.py`);
   каталог записей существует, записываем и (POSIX) имеет режим 0700;
   свободно >= 256 МиБ. Ожидаемый результат — `"ok": true`, код 0.
2. **Бэкап перед изменениями.** Каталог бэкапа должен быть приватным (0700):
   `python -m scripts.db_backup backup --state <db> --out <backup.sqlite>`.
   Скрипт использует SQLite backup API, проверяет `integrity_check`, пишет
   манифест `<backup>.json` с sha256, размером и числом строк по таблицам.
   Временные файлы и манифест создаются по контракту D02 (0600, без симлинков,
   журналируемая публикация). При незавершённой паре verify/restore-verify
   отказывают; после проверки остановки владельца выполнить `python -m scripts.db_backup
   unlock --out <backup.sqlite>`, затем `python -m scripts.db_backup repair --out <backup.sqlite>`.
   Постоянный `.guard` не удалять: он синхронизирует backup, repair и unlock.
   Цель не может совпадать с исходной БД (включая
   hardlink); существующая цель не перезаписывается без `--overwrite`.
   Сохранить sha256 в журнал релиза.
3. **Проверка бэкапа.** `python -m scripts.db_backup verify --backup <backup.sqlite>`
   — `"ok": true` (sha256, integrity, counts). Тампер с файлом или манифестом
   обязан давать `"ok": false` и код 1.
4. **Репетиция восстановления.** `python -m scripts.db_backup restore-verify --backup <backup.sqlite>`
   — копия бэкапа восстанавливается в изолированный временный каталог, сверяются
   integrity_check и число строк. Живая БД и исходный бэкап не изменяются.
5. **Версии и готовность.** После запуска приложения:
   - `GET /api/health` → `{"status": "ok", "service": "pro-climate-dialer", "version": "8.0", "outbound_ready": false, "outbound_blocker": "media_route_not_verified"}`;
   - `GET /api/ready` → 200 `{"status": "ready", "version": "8.0.0", "checks": {"database": true, "schema": true}, "outbound_ready": false, "outbound_blocker": "media_route_not_verified"}`; при недоступной БД/схеме — 503 `not_ready`.
   `outbound_ready=false` — намеренный гейт D01: звонки не идут до проверки
   медиа-маршрута на стенде. Это не ошибка развёртывания middleware.
6. **Диагностика.** `python -m scripts.deploy_diagnostics --state <db> --record-dir <dir>`
   — версия, Python, платформа, булевы флаги секретов, путь/размер БД,
   integrity_check и счётчики таблиц. Приложить JSON к журналу релиза.

## Rollback

Rollback выполняется в той же изолированной среде, production не затрагивается.

1. **Закрыть допуск новых звонков, не останавливая управляющий контур.**
   Прекратить подачу новых заданий/вызовов и не запускать обзвон. Установить
   внешний запрет допуска в обоих хранилищах:
   `python -m core.rollback_guard pause --middleware <db> --staging <staging-db>`.
   Маркеры `<db>.rollback-paused` не являются частью SQLite; при сбое или
   восстановлении старой БД они остаются закрытыми. Затем, пока
   middleware ещё работает (чтобы работали API-эндпоинты), проверить **оба**
   хранилища резервирования — `/api/health` этого не подтверждает:
   - middleware: durable-слот `outbound_session` — `GET /api/call/reconciliation`;
     при незавершённой/неизвестной сессии выполнить штатную реконсиляцию
     `POST /api/call/reconcile/{uuid}` (процедура A02 из
     `OFFLINE_EXECUTION_PLAN.md`), а не ручную правку SQLite;
   - `ProviderStateStore` (staging-очередь): `transaction()` → `state.active is None`.
   Только когда оба хранилища подтверждают отсутствие активной/неизвестной
   сессии, остановить **все** процессы middleware. Пока исход неизвестен —
   откат не начинать.
2. Вернуть предыдущую версию кода: `git checkout <previous_sha>` (или
   `git revert <deploy_commit>`), при необходимости
   `pip install -r requirements-test.txt`.
3. Восстановить БД из бэкапа шага 2: после независимого подтверждения
   остановки **всех** рабочих процессов удерживать контекст
   `core.rollback_guard.rollback_window(middleware, staging)` на протяжении
   всей офлайн-операции восстановления обоих файлов. Он проверяет наличие
   обоих маркеров, отсутствие незавершённых слотов/claimed-заданий и исключает
   параллельную A02-реконсиляцию. CLI `python -m core.rollback_guard check
   --middleware <db> --staging <staging-db>` — только предварительная проверка,
   не разрешение на последующую замену вне контекста. Контекст не останавливает
   процессы ОС и не заменяет проверку оператором. При остановленном процессе удалить
   `<db>-wal` и `<db>-shm`, скопировать `backup.sqlite` на место БД, для POSIX
   выставить владельца и режим 0600. Исходный бэкап не перезаписывать.
   **После восстановления старой БД не открывать outbound** до сверки: в
   откате теряются более свежие opt-out, бюджетные начисления, сведения о
   CRM-доставке и незавершённые сессии; их нужно сверить/перепроверить по
   логам, очереди и отчётам, прежде чем снова разрешать звонки. Внешние
   маркеры не удаляются автоматически и не снимаются через обычный resume очереди.
   Удаление допускается оператором только после остановки процессов,
   подтверждения отсутствия активных сессий, сверки потерь и отдельного решения
   об открытии допуска. Доступ к приватному каталогу — доверенная граница;
   произвольный процесс с тем же UID вне протокола не изолируется.
4. Проверить сам восстановленный файл, а не только исходный бэкап:
   `python -m scripts.db_backup verify --backup <backup.sqlite>` (исходный
   артефакт), затем `PRAGMA integrity_check`/`python -m scripts.deploy_diagnostics
   --state <db>` на восстановленной БД и повторить preflight шага 1.
5. Запустить приложение, проверить `GET /api/health` и `GET /api/ready`.
6. Записать в журнал: SHA до/после, sha256 бэкапа, время, результат проверок,
   а также какие изменения (opt-out/бюджет/CRM) могли быть потеряны откатом.

## Границы

- Процедура проверена офлайн-тестами (`tests/integration/test_d04_deploy.py`):
  preflight, backup/verify/restore-verify, readiness, отсутствие секретов в
  диагностике. FreeSWITCH, реальные провайдеры и сеть не проверяются.
- Windows-проверки носят функциональный характер; требования 0600/0700 —
  только POSIX (как и в D02).
- Production-изменения, реальный деплой и пилот — вне D04 (этап E, оператор).
