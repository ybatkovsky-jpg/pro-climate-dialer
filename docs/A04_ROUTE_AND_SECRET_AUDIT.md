# A04 — инвентаризация маршрутов и ротация секретов
Дата: 14.12.2026. Снимок до изменений: 14a5e8ecf5d5f554d6c0fd73b614e4427b07833d.
Проверено содержимое файлов, импортов и unit-файлов репозитория. SSH, живой процесс,
реальные ключи и аккаунты не проверялись. Текущее состояние production НЕ доказано.

## Маршруты и точки входа
| Файлы | Доказательство / решение |
|---|---|
| main.py | main() импортирует middleware.app:app и запускает uvicorn для middleware.app:app. |
| middleware/app.py | startup импортирует core.esl_client.esl_client и outbound_events; bind и reconnect_idle. |
| middleware/api.py | start_call импортирует core.esl_client и CallHandler; media gate сохраняется закрытым. |
| core/esl_client.py, core/call_handler.py, core/realtime_client.py | ESL FreeSWITCH -> обработчик -> Yandex; это выбранный маршрут, не подтверждение работающего звука на production. |
| deploy/systemd/ai-caller.service, fs-ai-dialer.service | ExecStart python main.py; альтернативные unit-файлы. |
| deploy/systemd/fs-ai-middleware.service | Ранее ошибочно ссылался на middleware.api:create_app; теперь middleware.app:app. Все три unit-файла взаимоисключающие, а не три параллельных процесса. |
| ari_agent.py, ari_agent_v2.py, ari_agent_v3.py, ari_agent_v4.py, ari_agent_v5.py, ari_agent_v6.py, ari_agent_v4.py.bak.vosk | Исторические Asterisk ARI агенты; не импортируются выбранным entrypoint, запуск/импорт заблокированы до внешних библиотек и сетевых действий. |
| call_ari_full.py, call_ami.py, call_novofon.py, call_originate.py, call_outbound.py, call_telphin_ari.py, call_telphin_v6.py, make_call.py | Исторические ручные ARI/AMI originate; не производственные entrypoints, запуск/импорт заблокированы. |
| proklimat_agi_dialog.py, novofon_sip_reg.py | Исторические Asterisk AGI / ручная SIP-регистрация; запуск/импорт заблокированы. |
| switch_agent.sh | Ранее мог запускать ARI systemd и записывать секрет в override; теперь безусловный отказ. |
| fs_ai_agent.py, fs_ai_agent_v2.py — fs_ai_agent_v7.py, one_shot_call.py, vladimir_call.py | Устаревшие самостоятельные ESL-варианты с обходом middleware; выключены, сохранены очищенные исходники для справки. |
| fs_ai_agent_v8.py, scripts/staging_duplex_call.py, scripts/staging_smoke.py | Только явный изолированный staging с отдельным состоянием, бюджетом и разрешением; не production entrypoint. |
| yandex_speechkit.py | Вспомогательный SpeechKit-код, не самостоятельный телефонный маршрут; ключ из окружения. |

Источники: main.py, middleware/app.py, middleware/api.py, core/call_handler.py,
deploy/systemd/*.service, switch_agent.sh и перечисленные исторические файлы.
Справочный ARI-код не валидируется как рабочий протокол: он неэксплуатируемый.
Тест импорта проверяет выбранный entrypoint; тест запуска проверяет запрет
каждого legacy файла. Установленные вне репозитория службы и старые checkout
не контролируются этим коммитом; оператор должен отключить их до выкладки.
Systemd Conflicts страхует именованные старые сервисы; не является глобальной
блокировкой произвольного процесса вне репозитория.

## Секреты и порядок действий оператора (P0, не выполнено)
Никаких значений ключей в отчёте. В git-истории секреты уже присутствуют:
считать скомпрометированными независимо от активности или приватности репозитория.

| Секрет | Источник и использование до исправления | Где отозвать / заменить |
|---|---|---|
| LLM_API_KEY (RouterAI) | ari_agent_v3.py:24; URL routerai.ru/api/v1/chat/completions, отдельный ключ | Кабинет RouterAI, API-ключи проекта: отозвать старый, выпустить новый только если нужен разрешённый сервис. |
| LLM_API_KEY (второй ключ) | proklimat_agi_dialog.py:16; fallback отличался от RouterAI; URL по умолчанию openrouter.ai | Проверить владельца и issuer по кабинету/журналам (префикс сам по себе не доказывает issuer); отозвать найденный ключ в OpenRouter либо фактическом провайдере. |
| YC_API_KEY | one_shot_call.py:9; SpeechKit TTS tts.api.cloud.yandex.net | Yandex Cloud IAM, сервисный аккаунт, API-ключи: удалить опубликованный ключ и заменить разрешённые переменные YANDEX_API_KEY / YC_API_KEY / YC_REALTIME_API_KEY, если они используют его. |
| ARI_PASS / AMI_PASS | ari_agent*.py, резервная копия, call_*.py и make_call.py; в проверенных файлах один пароль использовался и в ARI, и AMI | Asterisk ari.conf / manager.conf, отозвать доступ старых пользователей и заменить пароли, проверить журналы; не запускать ARI. |
| SIP_PASS | novofon_sip_reg.py:10; регистрация sip.novofon.ru | Личный кабинет Novofon, SIP-учётная запись/транк: сменить пароль, проверить регистрацию и историю вызовов. |
| ESL_PASSWORD | core/esl_client.py, fs_ai_agent.py/v2–v8, one_shot_call.py, vladimir_call.py, config/settings.yaml | FreeSWITCH event_socket.conf.xml: заменить известный default на отдельный сильный секрет, ограничить доступ; передать только через EnvironmentFile. |
| API_KEY | middleware/auth.py и .env.example: прежний известный default | Сгенерировать случайный ключ для middleware, заменить во всех разрешённых клиентах; отозвать старый. |

Порядок: 1) отключить старые службы/проверить начисления и журналы; 2) отозвать
опубликованные ключи, согласовать замену и минимальные права; 3) передать
новые значения только по закрытому каналу в приватный EnvironmentFile, не в git,
не в systemd override с открытым текстом и не в чат; 4) отдельно согласовать
очистку git-истории (все ветки/теги, зеркала и клоны) и проверку secret scanning.
Не переписывать историю и не менять main без разрешения владельца.

## Конфигурация и проверка
На startup middleware требует ESL_PASSWORD, API_KEY, YANDEX_API_KEY: отсутствие,
пустое значение и известные заглушки запрещены до открытия сокета. Опциональные
B24/WhatCRM credentials не получают дефолтных секретов. v8 требует секреты
только при --call; --help, --status и --init-state не открывают сеть.
tests/conftest.py с фиктивными токенами не менялся.
Офлайн-проверка: tests/integration/test_a04_security.py, проверка рукопожатия
в tests/test_voice_stability_offline.py с явной тестовой конфигурацией.
Проверка паттернов — защита от перечисленных классов регрессий, не доказательство
отсутствия любого возможного секрета или очистки git-истории.
