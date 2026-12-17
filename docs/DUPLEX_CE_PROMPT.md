# Дуплекс Yandex + утверждённый сценарий Voice Studio: тестовый контур

Дата проверки: 2026-12-17. Старый v8 не изменялся и остаётся рабочим fallback.

## Что реализовано

- `voice_studio/prompt_compiler.py` — детерминированная компиляция утверждённой версии
  сценария в системный промпт. Промпт содержит цель, шаги, переходы по интентам,
  глобальные правила отказа/opt-out/unsafe, лимиты и ограничения на выдуманные факты.
  Внутренние ID узлов не должны произноситься моделью.
- `GET /studio/api/v1/versions/{version_id}/prompt` — экспорт промпта только для версии
  в состоянии `text_approved`; в ответе есть `prompt`, `prompt_sha256`, `graph_digest`,
  `version` и метаданные сценария. Права: owner/admin/manager.
- `core/yandex_duplex.py` принимает `instructions` (готовый промпт). Провайдер ждёт
  финальный `session.updated` с запрошенным голосом: Yandex сначала присылает
  обновление с голосом по умолчанию, затем с запрошенным. `rate=null` в ответе
  означает, что Yandex не эхо-подтверждает частоту, но фактически применяет
  запрошенные 8 кГц: для выходного потока это проверено сравнением размера PCM
  при 8 и 24 кГц, входной 8-кГц поток работал в живом звонке.
- `scripts/staging_duplex_call.py`:
  - `--prompt-file PATH` — UTF-8 файл с промптом для `--mode yandex`;
  - `--confirm-community-module` — явное использование Community Edition 1.1.0
    (не более 10 одновременных каналов); коммерческий флаг остаётся для production;
  - штатное закрытие медиа при повесе абонента больше не считается аварийным
    (`media_closed`), а ожидается событие ESL и слот освобождается.

## FreeSWITCH

На тестовом московском узле установлен пакет вендора
`mod-audio-stream_1.1.0-1~deb12_amd64.deb` (Community Edition), зависимости
`libevent-2.1-7t64`, `libevent-pthreads-2.1-7t64`, `libevent-openssl-2.1-7t64`.
Модуль загружается в `/opt/freeswitch/mod/mod_audio_stream.so` и добавлен в
`autoload_configs/modules.conf.xml`; перед изменениями сделан backup.
Фактически проверено: `module_exists mod_audio_stream` = `true`, модуль пишет
`Codec Activated L16@8000hz 1 channels 20ms`, канал `mod_audio_stream` работает
без ресемплинга.

## Порядок запуска

1. В Voice Studio создать voice profile и сценарий, отредактировать граф,
   сделать snapshot версии и утвердить её (`POST /versions/{id}/approve`).
2. Получить промпт:

       GET /studio/api/v1/versions/{version_id}/prompt

   Сохранить поле `prompt` в закрытый файл (0600) и зафиксировать `prompt_sha256`.
3. На голосовом узле подготовить отдельную state-БД, бюджет и тариф:

       python -m scripts.staging_duplex_call --init-state --state /private/duplex.sqlite
       python -m scripts.staging_voice_budget --state /private/duplex.sqlite configure \
         --period YYYY-MM --limit-rub 5000
       python -m scripts.staging_voice_budget --state /private/duplex.sqlite register-tariff \
         --file /private/duplex-tariff.json

4. Запустить изолированный звонок (подставить разрешённый тестовый номер,
   caller-id, gateway и пути; секреты — только из локального env):

       python -m scripts.staging_duplex_call \
         --call AUTHORIZED_INTERNAL_NUMBER --state /private/duplex.sqlite \
         --caller-id AUTHORIZED_CID --gateway TEST_GATEWAY \
         --confirm-internal-test --confirm-community-module \
         --mode yandex --yandex-model speech-realtime-max-tts-live/latest \
         --yandex-voice sofia --prompt-file /private/duplex-prompt.txt \
         --confirm-paid-cloud --budget-period YYYY-MM \
         --tariff-revision duplex-ce-test-YYYY-MM --reserve-rub 1000

   Для production использовать коммерческий модуль и
   `--confirm-commercial-module`; CE-флаг не является обходом production-гейта.

## Результат тестового запуска

- Изолированный звонок через `YandexDuplex` и `mod_audio_stream` состоялся:
  аудио шло в обе стороны, Yandex отвечал, звонок завершился штатным повесом
  абонента. Старый `proclimate-voice` и старый телефонный контур при этом
  оставались активными.
- В тестовом звонке было 30 ответов модели; аудиомодуль работал на 8 кГц.
  Метрики и состояние остались в отдельной `duplex-state.sqlite`; бюджетный
  hold не считается фактическим списанием без CDR/reconciliation.
- В конце первого прогона выявилась гонка: при закрытии медиа после повеса
  `YandexDuplex` мог отдать `ExceptionGroup(media_closed)`, из-за чего слот
  оставался занят. Исправлено в `ab71660`; штатный `media_closed` теперь
  завершает разговор без ошибки, а слот освобождается. После этого фикса
  живой звонок не повторялся; исправление покрыто unit-тестом.
- Первый запуск также выявил, что Yandex присылает два `session.updated`
  и не эхо-подтверждает `rate`; строгая проверка формата исправлена в `69db264`.

## Ограничения

- Промпт — инструкция для свободного диалога, а не детерминированный исполнитель
  графа. Он не гарантирует дословное соблюдение ветвлений; для критичных правил
  нужны проверки/guardrails на уровне приложения.
- Включены только аудио-инструкции. Инструменты (`tools: []`), CRM, завершение
  звонка по решению модели и запись результата требуют отдельного app-layer.
- В `tools` не включены функции; сценарий не может сам совершать бизнес-действия.
- Автоматическая доставка промпта из Studio в voice-узел по hybrid-каналу и
  кнопка/раздел экспорта в UI ещё не добавлены: тестовый запуск использует
  экспорт через API и закрытый файл. Это следующий шаг для бесшовного сценария.
- CE 1.1.0 ограничена 10 одновременными каналами; при необходимости большего
  числа каналов потребуется коммерческая лицензия.
- Тестовые файлы состояния и записей содержат тестовый номер/реплики и не
  должны попадать в Git, логи или общие каталоги.
