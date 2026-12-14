# B06 — офлайн-проверка голосового конвейера

## Предыдущая проверка и исправление
SHA 6d23ed7, CI 49241751359: Linux legacy-collection и offline зелёные;
windows-smoke (21 тест) **не включал B06**. Технадзор воспроизвёл на Windows
4 failed / 8 passed для test_b06_pipeline.py. B06 не принят.

Причина гонки в тестах: пачки PCM подавались по sleep(.01) вместо подтверждения
потребления; при медленном планировании могли переполнить транспорт до лимита
реплики. В исправлении подача в тестах STT overflow / utterance_limit синхронизирована
с обработанными кадрами и отдельно проверяется отсутствие media overflow.
Установленная первичная причина неизменна, ошибки teardown — вторичная диагностика.
Истечение deadline сохраняет TimeoutError даже если финализатор возвращает ConnectionError.
Если транспорт действительно оборвался раньше любого лимита, причина media_closed
или media_input_overflow; не подменять её ещё не достигнутым лимитом.

## Повторная проверка: выявленные регрессии
SHA c0811f3, [CI 49242910156](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49242910156):
Linux integration+e2e 2 failed / 156 passed; windows-b06 4 failed / 12 passed.
Два новых теста на точный текст исключения показали, что add_note() попадает
в отображаемое pytest сообщение. Две серии по 100 циклов на Windows выявили
смену identity внутренней asyncio IocpProactor.accept.<locals>.accept_coro
у работающего тестового HTTP-сервера, а не утечку задачи конвейера.

Исправление: вторичные ошибки сохраняются в exception.secondary_errors
(список структурированных записей operation/type, при наличии media_reason)
и существующих observation.cleanup_errors; args, str и __notes__ не изменяются.
Точные regex-проверки всех первичных причин сохранены и дополнены assert args,
secondary_errors и отсутствия notes. Playback flush и staging teardown используют
тот же контракт.

Leak check сравнивает наборы всех живых задач, кроме фактической внутренней
корутины Windows stdlib asyncio.windows_events с точным code.co_qualname
IocpProactor.accept.<locals>.accept_coro. Исключения по имени Task-N, voice-*
или по принадлежности aiohttp не допускаются. На POSIX проверяются все задачи.
Дополнительно проверяется закрытие runner.sites и WS после каждого вызова,
а у провайдерского fixture — runner.sites и listening socket при завершении.
Отдельный негативный тест преднамеренно оставляет три задачи приложения,
включая имена Task-61 и IocpProactor.accept.<locals>.accept_coro: leak check
обязан обнаружить все три, после отмены — снова пройти. Обе серии 100 циклов
и прежние проверки причин/PCM сохранены. B06 пока OPEN.

## Проверяемый путь
Единственный существующий staging path:
MediaBridge (реальный loopback WebSocket mod_audio_stream contract) →
duplex_conversation → ToneStreamingSTT (мок только native inference) →
OllamaStreamingLLM (реальный HTTP/NDJSON, локальный эмулятор сервера) →
QwenOmniStreamingTTS (реальный HTTP PCM24 kHz, локальный эмулятор) →
TelephoneTTS/PCM24To8 → stream_turn → MediaBridge.
В эмуляторе внешнего FreeSWITCH выход записывается существующим
PersistentFifoWriter в настоящий POSIX FIFO, читается побайтно и сравнивается
с ожидаемым PCM. FIFO — проверка границы, не новый production route.
На Windows POSIX FIFO недоступен: реальный WS, те же адаптеры и побайтовые
проверки через буфер эмулятора FreeSWITCH. Новый обязательный job windows-b06
запускает весь tests/integration/test_b06_pipeline.py (без skip/xfail).
Доказательство: результаты job legacy-collection (POSIX) и windows-b06
на том же SHA исправления: [Voice stability offline — runs](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/workflows/voice-stability.yml?query=branch%3Adev%2Fvoice-stability).
Статус проверяется в Actions, B06 остаётся OPEN
до зелёного CI и приёмки технадзором.
 
- 100 полных новых сессий с измерением общего числа входных/выходных samples,
  сравнением байтов FIFO, PCM16 и амплитуды, сверкой задач asyncio.
- Отдельно 100 двунаправленных конверсий SoXR 8↔48 kHz, переменный размер
  фрагментов, точная суммарная длительность и отсутствие насыщения на тестовом
  сигнале. Native Qwen использует 24→8 kHz, а не 48 kHz.
- 100 отмен активного HTTP TTS и перезапусков. Старый поток закрывается до
  flush, приём новой реплики после ACK; leak check сравнивает наборы задач
  с указанным выше узким исключением только для внутреннего Windows accept.
- STT input 50 frames, media input configurable bounded frames, text queue 32
  deltas. Переполнение отклоняется явно, генерация текста ждёт потребителя.
- VAD: 3 voiced frames (60 ms), настраиваемый threshold и pause_frames
  (20 ms/frame), max utterance fails closed, timeout STT incl. finalization,
  timeout waiting input; completion observed without an extra caller frame.
- Native worker cancellation cannot stop the native thread itself; executor
  future observed, adapter quarantined, no reuse. Cooperative async tasks
  are joined. Uncooperative external code remains a process-level failure.
 
- Отдельные регрессии: потеря транспорта при cleanup для utterance_limit,
  stt_turn_timeout, media_input_timeout; раннее фактическое закрытие без лимита
  сохраняет собственную причину. 100 сессий и 100 отмен сохраняют точные
  проверки байтов, счётчиков и набора живых задач, теперь после каждой сессии.

## Ограничения
ACK break + simulated FIFO drain proves local ordering at the emulated peer,
not actual FreeSWITCH cross-channel ordering, remote sound buffer or audible
stop. The deployed middleware's production FIFO transport is still gated;
the test does not connect real FreeSWITCH or verify physical PCM routing.
No paid providers, real numbers, production deployment or CRM write.
Actual acoustic timing and hardware verification stay in E01–E03.
