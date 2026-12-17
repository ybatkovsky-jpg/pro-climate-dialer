# Аврора / КПРФ: детерминированный сценарий

Telephone staging scenario for the new Yandex Realtime engine. The caller-facing
behaviour is controlled by `core/aurora_dialogue.py`; the audio runner is
`core/aurora_yandex.py`.

## Why a controller instead of one long prompt

The speech-to-speech model is not trusted to choose scenario branches. It
classifies each caller reply through the `route(intent)` tool, and then speaks
one prepared line selected by the controller. Hard rules such as «нет» on
availability, «больше не звоните», verification of the number source and the
final farewell are enforced in code.

The controller is deterministic, but it is not a fixed script:

* a caller «да» or «интересно» is recognised from the ASR transcript as a
  fallback for known router weaknesses;
* a short answer can trigger the router before its transcript is published; the
  controller waits briefly for the transcript before applying that fallback;
* objections use the prepared answers from the approved scenario;
* meta questions such as «Тебя можно перебивать?», «Я хочу подискутировать» and
  «Чем коммунизм лучше капитализма?» have explicit branches;
* general questions about the program are not answered with invented facts —
  the bot points to the official program at `kprf.ru` and offers official
  regional contacts.

## Stages and terminal rules

1. First caller sound → greeting and availability question.
2. «Удобно» → party position and interest question.
3. Refusals and objections → prepared answer, then the current question is
   repeated. A refusal does not silently end the call.
4. Explicit interest → official regional contacts/contact request.
5. Contacts accepted → official site and final farewell; contacts declined →
   final farewell.

Terminal actions:

* busy / no time — thanks and ends;
* explicit goodbye — final farewell;
* «больше не звоните» — the call ends immediately, the number is written to the
  private do-not-call JSON file, and a subsequent staging run refuses to dial
  it;
* no `unknown` branch and no model-invented facts.

The bot never speaks over the caller: input audio is not sent to Yandex while a
scripted response is playing. The post-playback deaf window is reduced to the
0.25 s tail needed for acoustic echo. This means real barge-in is not supported
yet; it needs echo cancellation.

## Voice and style

* Model: `speech-realtime-max-tts-live/latest`.
* Voice: `sofia`, LiveTTS.
* Speed: 1.1 (the provider accepts `audio.output.speed`).
* Server VAD silence: 700 ms.
* Role/style instructions ask for a sociable, cheerful, energetic Aurora.
* Before a selected reply, the controller may add a short acknowledgement from
  a small pool: «Отлично!», «Ага, поняла!», «Очень хорошо, я вас поняла!»,
  «Да-да, слышу вас.», «Поняла вас.». The acknowledgement is part of the same
  response, so it adds no extra round-trip. It is not added to the greeting, to
  `unknown` or to hard-stop/terminal branches where it would be inappropriate.
  A combined «настроение так себе + можно ли перебивать» reply addresses both.

## Running a staging call

Run from the deployed Moscow checkout with the normal staging guard flags. The
scenario-specific flags are:

```text
--mode yandex --dialogue aurora --yandex-model speech-realtime-max-tts-live/latest
--yandex-voice sofia --number-source "<truthful source description>"
[--do-not-call-file <private-json-file>]
```

`--dialogue aurora` cannot be combined with `--prompt-file`. Recording uses the
existing `--record-dir` staging option. The suppression list defaults to the
state path with the `.do-not-call.json` suffix; it is checked before a call is
originated. Do not place real telephone numbers, credentials or private
infrastructure values in this repository or in test artifacts.

## Verification

Relevant offline tests:

* `tests/unit/test_aurora_dialogue.py` — stage transitions, objections,
  transcript hints, acknowledgements and terminal rules;
* `tests/unit/test_aurora_yandex.py` — scripted WebSocket/audio task loop,
  transcript override, acknowledgements, final farewell and terminal outcome;
* `tests/unit/test_yandex_duplex_instructions.py` — provider config, VAD,
  voice and speed.

Call metrics include a `route_trace` with the router intent, transcript hint,
used intent and transcript readiness, plus the assistant transcripts Yandex
returned. The staging log is private; do not publish it.

A staged live call still requires a consented test number. Recordings and
transcripts from test calls belong in local private artifacts, outside Git.
