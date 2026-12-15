# F09 — детерминированный runtime, recorded playback и offline duplex: отчёт приёмки

Статус: F09a и F09b приняты владельцем; F09c реализован, программные CI зелёные; F09 предъявляется к итоговой приёмке. Ветка `dev/voice-scenario-studio`. Программный HEAD `8e7ab198299280f056a8563a782a533458f31ae8`. Документационный коммит имеет отдельные CI; их результаты не наследуются от программной ревизии.

Основание: [F01_ARCHITECTURE_AND_CONTRACTS.md](F01_ARCHITECTURE_AND_CONTRACTS.md), §9–10, §15; принятый [F08_RECORDING_ACCEPTANCE.md](F08_RECORDING_ACCEPTANCE.md).

## 1. Коммиты и доказательства

| Срез | SHA | Voice stability offline (main gate) | Studio frontend |
|---|---|---|---|
| F09a pure router | bd065c645e322e9db6db9e453654a6a85b4d0074 | покрыт последующим F09a gate | [49596056591](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49596056591) success |
| F09a router tests | 96418336833f1d311c154ce9fa6a05adbde13e92 | покрыт последующим F09a gate | [49596131841](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49596131841) success |
| F09a typed facts/provenance | 6e0655b57e920baac2884aaaacde0baeb3154eed | [49596992993](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49596992993) success | [49596992611](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49596992611) success |
| F09a acceptance gate | f37c6e78c8146dc4e2223f43b0f9706dccce0d2b | [49597066567](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49597066567) success | [49597066562](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49597066562) success |
| F09b recorded player | 7f89a2bb24a3c21814aed9b81426463bf4e5f078 | покрыт последующим F09b gate | покрыт последующим F09b gate |
| F09b player tests | ae7924f96fb92fe4090779d0af238fb8c8ca409e | выявлена Windows race отмены | исправлена ниже |
| F09b cancellation guard | dcaa4ef90809971a5cd6818f94a65b3cfb40ca46 | промежуточный фикс; Windows race оставалась | покрыт итоговым gate |
| F09b cancellation regressions | 5293706ced89ddd3aba77a5e69c71c065c4eda8a | Windows: 41 passed, 1 failed | покрыт итоговым gate |
| F09b isolated write task | 7bb5a88a93b9f402adedaa94dffe7530c1e10951 | покрыт итоговым gate | [49601454779](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49601454779) success |
| F09b acceptance gate | 200ab710f14e8957500b858c4afd8aa797884acb | [49601508398](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49601508398) success | [49601508301](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49601508301) success |
| F09c optional D06 response port | 3f2481c3c5638816de051ebbc4f22171d3998eb7 | [49603655463](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49603655463) failure: existing selector test flake; subsequent gates green | [49603655513](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49603655513) success |
| F09c F08 runtime adapter | 1f5009640effd62164e4f2e816355bbb6396431e | [49603745942](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49603745942) success | [49603745842](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49603745842) success |
| F09c integration/E2E gate | 8e7ab198299280f056a8563a782a533458f31ae8 | [49603871121](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49603871121) success | [49603871220](https://github.com/ybatkovsky-jpg/pro-climate-dialer/actions/runs/49603871220) success |

Финальный программный gate независимо проверен через GitHub Actions: оба workflow completed/success. Остальные перечисленные результаты и локальные Windows-прогоны предоставлены владельцем при поэтапной приёмке. Промежуточные коммиты без отдельных подтверждённых run ID не объявляются независимо зелёными. Main gate означает workflow Voice stability offline, а не merge в ветку main.

Локальные Windows-результаты владельца:
- F09a: 25 passed (f37c6e7), принят.
- F09a + F09b: 44 passed (200ab71), принят; повторно проверены проблемные сценарии отмены write.
- F09c: `test_f09_duplex.py` — 5 passed (8e7ab19).
- Суммарно 49 F09 cases по этим контрольным срезам; не утверждается отдельный единый локальный прогон всех 49 на финальном SHA.

## 2. F09a — pure router

[voice_studio/runtime_router.py](../voice_studio/runtime_router.py), [tests/integration/test_f09_router.py](../tests/integration/test_f09_router.py).

- Детерминированное решение на основе закреплённого digest графа и манифеста F08, полного покрытия utterances, соответствия text digest, идентификаторов и хешей ассетов.
- Immutable session state: node, turns, visited counts, facts; bounded graph rules and state. Превышение лимита ведёт к безопасному завершению.
- Классификация: разрешённый Intent enum, конечный confidence в допустимом диапазоне, evidence spans. Порог 0.70 предварительный. Неизвестное/неуверенное намерение или недостоверные данные — fallback; partial STT не вызывает переход.
- Глобальные opt_out/refusal/unsafe выше локальных маршрутов и лимита ходов; неуверенный критический сигнал завершает сессию для проверки.
- Типизированные facts text/number/boolean ограничены captures текущего Ask. Проверяется соответствие значения процитированному evidence; provenance включает node, turn, transcript SHA-256 и spans. Атомарный отказ при ошибке, не более 16 фактов, исходное состояние не мутирует.
- Результат: next node, utterance, pinned asset, fact updates, outcome draft, critical flag, reason. Нет вызова LLM, CRM или внешнего действия в pure router. Классификатор поставляет только данные; семантическая достоверность намерения требует независимой проверки.

## 3. F09b — RecordedResponsePlayer

[voice_studio/recorded_player.py](../voice_studio/recorded_player.py), [tests/integration/test_f09_player.py](../tests/integration/test_f09_player.py).

- Только разрешённые пары utterance/asset из проверенного pinned manifest. Полная проверка PCM bytes, SHA-256, размера, выравнивания и duration до первого write. missing_clip/changed_clip блокируют playback.
- MediaSink: PCM16 LE, mono, 8000 Hz, кадры до 320 bytes; один producer и максимум один активный write. Без TTS и аудиоустройств.
- Barge-in меняет generation, отменяет producer и ожидает завершения write; flush подтверждает сброс очереди до продолжения. Устаревший producer не отправляет следующий кадр. Disconnect и ошибки транспорта блокируют повторное использование; штатный повторный playback разрешён после завершения или успешной отмены.
- Windows race: вложенный asyncio.timeout повторно отменял producer, что могло скрыть проигнорированную первую отмену. В 7bb5a88 deadline ожидания write вынесен на отдельную дочернюю задачу через asyncio.wait, без конкурирующего cancel producer. В 200ab71 добавлены независимый write deadline и тест однократной отмены cancellation-resistant sink. Прежние негативные тесты сохранены.
- При stalled write транспорт poisoned; новый playback запрещён. Нельзя обещать остановку байтов внутри некооперативного транспорта: flush не считается подтверждённым, пока write не остановлен. Реальная акустическая остановка и latency вне F09.

## 4. F09c — offline duplex seam и реальные F08 assets

[core/duplex_conversation.py](../core/duplex_conversation.py), [voice_studio/offline_recorded.py](../voice_studio/offline_recorded.py), [tests/integration/test_f09_duplex.py](../tests/integration/test_f09_duplex.py).

Опциональный response_port=None добавлен в существующую D06 duplex FSM. Legacy LLM/TTS path остаётся default; legacy dialogue и recorded response port взаимоисключающие. Переиспользованы STT, PCM receive, endpointing, pre-roll, ограниченные очереди, barge-in и cleanup. Production callers не переключены на новый port.

Локальный адаптер открывает утверждённую версию F08 и готовый манифест через repository/PCMStore. При загрузке клипа повторно проверяются принадлежность org/version, consent, исходный hash, derivative ID/hash, QC passed и файлы. Никаких путей из ответа модели. Аудио подаётся через RecordedResponsePlayer.

E2E использует настоящие F08 upload/process/manifest, приватные PCM-файлы, синтетические записи, офлайн MediaSink и тестовый STT/классификатор:
1. hello -> delivered, question -> delivered.
2. Final transcript -> interested -> need -> playback pending.
3. Barge-in через входящие voiced PCM frames -> need interrupted -> flush.
4. Следующий final transcript не трактуется как ответ на недоставленный вопрос: fallback -> review -> delivered -> needs_review.
5. Проверяется отсутствие сохранённых фактов из прерванного вопроса, совпадение ID с pinned manifest, побайтовое равенство оставшегося playback разрешённому клипу, отсутствие устаревших кадров, состояние версии text_approved.
6. Дополнительные сценарии: disconnect, flush error, удаление и подмена настоящего PCM-файла после pin; безопасное завершение без дальнейшего воспроизведения.

Delivery events локальные (pending/delivered/interrupted/failed/not_required), не являются durable event log или подтверждением слышимости.

## 5. D06 baseline и известный флейк

Историческая принятая база D06/R6: a499225b006d73febc9a2f72dcf2373d39bc858d; F01 фиксирует 631 collected tests (471 integration/e2e + 160 unit). F09 не пересчитывает эту историческую цифру как текущий итог коллекции.

Default D06 сохранён: новые ветви активируются только явно переданным response_port; production routing, legacy stream_turn, существующие D06 тесты и конфигурация CI не переделаны. Новые test_f09_*.py включаются существующими Linux/Windows gates. Итоговый Voice stability offline gate 49603871121 зелёный, что подтверждает регрессионный прогон; это не доказывает отсутствие всех возможных регрессий.

Известный флейк: `test_concurrent_selectors_only_one_wins` в 49603655463 на 3f2481c (по отчёту владельца, несвязанный с F09 selector baseline). Последующие main gates 49603745942 и 49603871121 success. Тест не удалён, не ослаблен, не переведён в skip/xfail в рамках F09. Флейк не считается исправленным; при повторении требуется отдельное расследование D06. Причинная независимость не доказана отдельным анализом логов в этом отчёте.

## 6. Воспроизведение и границы

Из корня репозитория в существующем тестовом окружении:

```sh
python -m pytest -q tests/integration/test_f09_router.py tests/integration/test_f09_player.py
python -m pytest -q tests/integration/test_f09_duplex.py
```

Используются зависимости F08, включая pinned PyAV 16.0.1, и существующий PCM/STT/sink contract. Windows и Linux — через существующие CI. Реальный STT/LLM, физический микрофон/динамик, FreeSWITCH, ESL, originate, реальная телефония, CRM, production admission, публикация и F10 simulation не реализуются и не запускаются в F09. Не сертифицируются акустический barge-in, длительная нагрузка, смысловое соответствие записи тексту, калибровка классификатора, долговечная дедупликация событий, коммерческий или юридический допуск. F10 не начат.

Программный F09 готов к приёмке владельцем. Окончательное закрытие после зелёных CI документационного коммита и явного решения владельца.
