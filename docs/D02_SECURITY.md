# D02 — безопасность, инвентаризация и условия допуска

Дата проверки: 14.12.2026. База: принятый D01 (`360c80f`), затем основной
`D02.diff` и дополнение D02. D02 не считается принятым до зелёного CI и
приёмки технадзором. Live middleware/staging, серверные журналы, реальные
учётные записи и инфраструктура не проверены. Production media gate закрыт.

## 1. Инвентаризация данных и границ

Здесь только имена конфигурации и места обработки, без значений ключей,
реальных телефонов, тел сообщений и записей разговоров. Дополняет A04, а не
заменяет его список на ротацию.

| Граница / файлы | Чувствительные данные | Правило и остаточный риск |
|---|---|---|
| `main.py`, `middleware/app.py`, systemd, reverse proxy, `.env`, EnvironmentFile | Все переменные окружения, URL, заголовки, ошибки запуска | Пустой/дефолтный обязательный секрет запрещён, umask 077 на live startup; access log отключён в `main.py`. При альтернативном запуске uvicorn, systemd и на прокси отдельно отключить/очистить query, headers, body и traceback. Не выгружать окружение, `systemctl show`, дампы памяти и конфиг в общие журналы. |
| `middleware/api.py`, `middleware/auth.py` | `X-API-Key`, входные телефоны, текст, OAuth, неверные JSON/поля | Изменяющие маршруты требуют заголовок до разбора тела; `api_key` в URL отвергается, сравнение hmac.compare_digest; модели запрещают extra, ошибки валидации не содержат input. Возвращаемые авторизованным клиентам история, сделки, очередь и CRM outbox остаются персональными данными, это не публичные отчёты. Не публиковать raw responses. |
| `middleware/auth.py`, `middleware/bitrix.py`, B24 install/events/outbox | B24_CLIENT_ID, B24_CLIENT_SECRET, access/refresh tokens, member_id, портал, ID сделок | POST body, не URL; редиректы в защищённом OAuth/REST-контуре запрещены; при ошибке refresh не читать/логировать тело. Токены JSON в приватном каталоге, атомарное сохранение. Webhook требует ключ: это не проверка нативной подписи Bitrix24. До live нужен проверенный доверенный ingress/адаптер, добавляющий заголовок после проверки источника; не открывать webhook без auth ради интеграции. |
| `middleware/whatcrm.py`, `middleware/api.py`, classifier | WHATCRM_API_TOKEN, номера и тела входящих/исходящих сообщений | Строгий envelope и nested payload, заголовок API_KEY, log только категорий/результата. Текст и телефон нужны для бизнес-логики и хранятся в приватной БД. Mock store не экспортировать. Адаптер доставки webhook и upstream TLS проверяются оператором. |
| `core/esl_client.py`, `core/legacy_esl.py`, `core/telephony_contract.py`, FreeSWITCH | ESL_PASSWORD, SIP caller/destination, originate/event body, UUID, причины завершения | ESL только numeric loopback, staging — 127.0.0.1. Не журналировать команды и сырые события, проверить ACL и bind FreeSWITCH, CDR и console logs; на FreeSWITCH отдельно настроить suppress log и права. Приложение не контролирует системные журналы FreeSWITCH. |
| `core/freeswitch_media.py`, FIFO, `core/realtime_client.py`, `core/yandex_duplex.py`, `core/call_handler.py` | Одноразовый STREAM_EXTRA_HEADERS bearer, PCM, транскрипты, provider tokens, provider errors | WS на 127.0.0.1, access log отключён, bearer одноразовый; не печатать заголовки, PCM и исходные тексты. Realtime error и невалидный JSON логируются общей категорией. Внешние облачные WSS/HTTPS — отдельные разрешённые TLS-клиенты, не локальный media WS. |
| `core/commercial_sources.py`, `scripts/check_commercial_sources.py`, local lab, `scripts/staging_duplex_call.py` | MP_CATALOG_SERVICE_TOKEN, PROKLIMAT_API_TOKEN, ключи облака/локального TTS, коммерческие данные, диалоги | Не включать debug HTTP и raw prompts; интерактивная лаборатория намеренно показывает разговор оператору, её stdout не является обезличенным отчётом и не должен собираться в общий лог. Проверить доступ к локальным портам, реальные учётные записи и фактический состав сторонних библиотек. |
| `middleware/models.py`, `database.py`, `queue.py`, `circuit_store.py`, `core/provider_state_store.py`, `voice_budget.py`, `voice_accounting.py` | SQLite, WAL/SHM/journal, телефон, сделки, consent, transcript/messages, CDR, evidence | `private_database` перед открытием проверяет путь, parent, обычный файл, владельца/0600 на POSIX, количество hardlinks; при создании/миграции корректирует права существующего DB. Приватный каталог 0700, отдельные staging/middleware БД. Backup, копии, экспорты и SQL dump — те же ограничения и политика хранения. Нет шифрования SQLite at rest; шифрование диска/backup и retention — оператор. |
| `core/recording_validation.py`, `middleware/crm_recording.py` | WAV, локальный путь, hash, file_id, CRM link | Запись только в 0700, файл UUID 0600, O_EXCL/O_NOFOLLOW, верификация WAV; не считать локальный путь доставкой. Отдельно проверить UID FreeSWITCH, ACL, сохранение прав после реальной записи, права Bitrix Disk и удаление по retention. |
| `scripts/staging_smoke.py`, `staging_smoke_review.py`, `core/smoke_crm.py`, operator artifacts | UUID, 9 полей, путь записи, CRM status, CDR и подтверждения | UUID до originate в отдельном 0600 JSON. Отчёт не включает произвольные поля наблюдений, номера, тела provider errors; только подтверждённая стоимость либо null. Файлы отчётов 0600, запрет перезаписи. Путь WAV и UUID — служебные идентификаторы; использовать каталог без персональных данных и секретов в имени. CLI argv, stdout/stderr и shell history защищать отдельно, не передавать секреты как CLI args. |
| Исторические ARI/AMI/SIP/ESL агенты, `.bak`, git history, старые checkout, CI artifacts | Секреты прошлых версий и возможные клиентские данные | A04 блокирует запуск старых маршрутов, но не удаляет опубликованные секреты из истории. Не запускать legacy, запретить старые службы, не копировать секреты в diff/репорт. CI только с синтетическими данными. |

Остаточные ограничения: это адресная минимизация логов, а не универсальный DLP.
Например, произвольные исключения из внешней библиотеки, tracebacks отдельных
необработанных ошибок, свободные локальные пути, CLI diagnostics, access log
внешнего ingress и сторонний debug могут содержать введённые данные. На live
не разрешать debug и необработанные traceback клиенту; перед открытием шлюза
проверить фактические журналы, настройки прокси, права, policy хранения и
авторизованные read endpoints. Симлинки/обычные файлы проверяются, но доступ
другого процесса с тем же UID и гонки в недоверенных родительских каталогах
не исключены; необходим контролируемый путь и отдельный сервисный пользователь.
Windows — переносимые offline тесты, не эквивалент проверки POSIX 0600/0700.
На Windows ветка теста симлинка проверяет предикат отказа, а не выдачу ACL.

## 2. Список на ротацию — выполняет оператор

| Секреты / область | Действие |
|---|---|
| ESL_PASSWORD | Сменить в FreeSWITCH event_socket и private EnvironmentFile; ACL только loopback. |
| API_KEY | Отозвать старый, выпустить случайный новый, заменить у разрешённых клиентов и ingress обоих webhook. Отдельно ограничить роль/область использования. |
| B24_CLIENT_SECRET, B24_CLIENT_ID, OAuth access/refresh | Проверить приложение и права; перевыпустить secret и авторизацию, отозвать старые grants/tokens, заменить приватный token store. Client ID и member ID не пароли, проверить привязку к владельцу. |
| WHATCRM_API_TOKEN | Перевыпустить в кабинете ЧтоCRM, отключить старые webhook integrations, проверить журнал операций. |
| YANDEX_API_KEY, YC_API_KEY, YC_REALTIME_API_KEY | Проверить IAM и сервисные аккаунты, отозвать опубликованные ключи, выпустить отдельные минимально привилегированные credentials. Folder IDs — идентификаторы, проверить привязку. |
| MP_CATALOG_SERVICE_TOKEN, PROKLIMAT_API_TOKEN, ключи локальных TTS/LLM | Перевыпустить в соответствующих сервисах, раздельные test/prod scope; удалить неиспользуемые. |
| A04: LLM_API_KEY RouterAI/второй issuer, ARI_PASS, AMI_PASS, SIP_PASS, SIP/trunk credentials | Исполнить полный перечень A04_ROUTE_AND_SECRET_AUDIT.md, включая старые хосты, Novofon/Telphin, сервисы, пароли и найденные в истории значения. Не восстанавливать legacy. |
| Временные media WS tokens | Генерируются на сессию; не переиспользовать, не записывать в журнал. При компрометации завершить и сверить сессию. |

Сначала заблокировать старые маршруты и проверить доступ/расходы; затем
отозвать/заменить ключи, проверить минимальные права и доставку только через
закрытый секретный канал. Не помещать значения в git, сообщения, логи и
артефакты CI. Отдельно согласовать очистку истории и secret scanning; D02 не
переписывает git и не ротирует ключи. Оператор фиксирует факт, дату, issuer и
ответственного без значения ключа.

## 3. Операторская конфигурация и проверка прав

`.env.example` — шаблон с пустыми секретами/неподтверждённым номером; должен
отклоняться preflight, а не запускать звонок. Скопировать в приватный каталог,
заполнить разрешённые значения, оставить live закрытым до проверки. Для D01
согласовать `STAGING_INTERNAL_PHONE`, `STAGING_SMOKE_CRM_PORTAL`,
`STAGING_SMOKE_CRM_DEAL_ID`, `STATE`, `ARTIFACT`, `REPORT`, `RECONCILED_REPORT`,
`CDR_JSON`, тариф и бюджет. Новые файлы — отдельные имена, не перезаписывать
артефакты сверки. Проверить `APP_WORKERS=1`, loopback ESL и WS, внешний API только
за TLS ingress с лимитами и без query/body/header logs. Пример POSIX (без
секретов): `umask 077`, `install -d -m 700 private`, `chmod 600 .env` (если .env
уже создан). Все родительские директории принадлежат доверенным пользователям;
не исправлять симлинк chmod, а перенести данные в проверенный каталог.
Проверить реальную БД, токены, sidecars, WAV, отчёты и резервные копии через stat,
после остановки службы мигрировать старые небезопасные каталоги. Не запускать
production на Windows без отдельной реализации и проверки ACL.

## 4. Регрессионный контур

`tests/integration/test_d02_security.py` проверяет полный инвентарь 14 POST,
401 до разбора payload, запрет URL auth, пустой ключ, compare_digest, extra
forbid всех API-моделей, форматы/границы/вложенные webhook, отсутствие побочных
эффектов при 422, запрет GET install, отсутствие секретов в OAuth errors,
логах ЧтоCRM/Yandex и отчёте, атомарное хранение токенов, симлинки/hardlinks,
0600/0700, DB/recording, loopback ESL и фактический WS bind, отказ шаблона
preflight и прямые dependency pins. В старых тестах A05, E2E и classifier
проверяются новый Windows startup отказ, isolated DB и реальный Request с
ключом + валидированная модель. Проверки opt-out, circuit и запрета мутаций
не удалены. Новые тесты входят в Linux integration и Windows-smoke; отдельные
проверки B06-C04 идут в Windows-b06. Никаких skip/xfail не добавлено.

## 5. Зависимости: установленный факт, а не сертификат безопасности

Прямые зависимости закреплены через `==` в requirements.txt,
requirements-voice-lab.txt, requirements-test.txt. Это не lock полного
транзитивного дерева и не hash verification. T-one и коммерческий FreeSWITCH
модуль поставляются отдельно; их ревизии/поставка/лицензия требуют отдельной
инвентаризации. Проверка прямых pins выполнена тестом.

На 14.12.2026 точечная проверка GitHub Advisory Database выявила следующие
известные уязвимости у версий, зафиксированных в D02. Перечень НЕ полный.

| Закреплённая версия | Advisory, уровень | Затронутые версии / первое исправление | Статус |
|---|---|---|---|
| aiohttp 3.13.3 | [CVE-2026-34520 / GHSA-63hf-3vf5-4wqf](https://github.com/advisories/GHSA-63hf-3vf5-4wqf), Low | <=3.13.3 / 3.13.4 | OPEN, обработка управляющих символов в HTTP headers |
| aiohttp 3.13.3 | [CVE-2026-128131 / GHSA-h4cc-hm5h-fmm9](https://github.com/advisories/GHSA-h4cc-hm5h-fmm9), High | <=3.14.3 / 3.14.4 | OPEN, CPU exhaustion при декомпрессии, в том числе client/WS |
| python-multipart 0.0.29 | [CVE-2026-53539 / GHSA-5rvq-cxj2-64vf](https://github.com/advisories/GHSA-5rvq-cxj2-64vf), High | <0.0.30 / 0.0.30 | OPEN, CPU exhaustion при form parsing |
| python-multipart 0.0.29 | [CVE-2026-42561 / GHSA-pp6c-gr5w-3c5g](https://github.com/advisories/GHSA-pp6c-gr5w-3c5g), High | <0.0.27 / 0.0.27 | Закреплённая версия вне указанного диапазона; не означает отсутствие других CVE |

Это проверка диапазонов версий, а не подтверждение эксплуатации в проекте.
Защищённые JSON endpoints и loopback сокращают exposure, но не устраняют
уязвимости зависимостей. В этом остаточном патче версии не меняются без
проверенного обновления окружения. Перед live необходимо обновить как минимум
до версий с исправлениями (aiohttp >=3.14.4, python-multipart >=0.0.30, затем
проверить более новые advisories), зафиксировать проверенные точные версии,
прогнать CI и повторный аудит всего дерева. Не считать High закрытыми.

Полный онлайн scanner не выполнен: `pip-audit` отсутствует в рабочей среде,
а глобальный `pip check` сообщил сторонний конфликт moviepy/Pillow (не прямые
зависимости проекта). Это не результат проверки чистого окружения приложения.
В отдельном чистом окружении Python 3.12 установить проект из соответствующего
requirements, выполнить `python -m pip check`; получить SBOM/lock дерева и
проверить актуальную базу OSV/PyPI/GHSA с доверенным `pip-audit` (инструмент
установить в отдельное окружение, его версию зафиксировать). Например, для
каждого из трёх requirements: `python -m pip_audit -r requirements.txt` в
аудиторском окружении, аналогично для voice-lab и test. Не передавать секреты,
приватные индексы/URL и клиентские данные в отчёт аудитора. Сохранить только
версии, advisory IDs, диапазоны, решение и дату, скомпоновать отдельно от
рабочих credentials. Полный транзитивный аудит и устранение High — условие
live допуска, а не утверждение, что D02 CI устранил CVE.
