# Handoff — Аврора / КПРФ on the new voice engine

## Where we are

- Work branch: `feat/duplex-prompt` (all current Aurora work is here).
- Code baseline before this handoff commit: `6ab7daa`.
- Current build is pushed and deployed to the Moscow staging checkout; the old
  `proclimate-voice.service` has not been changed.
- This repository has no `.gsd` structure; this root file is the handoff.

## Last action

Fixed the short-answer routing failure seen in the previous live call. The
controller now clears the previous ASR transcript at
`input_audio_buffer.speech_started`, waits up to 0.9 s for the current transcript
when the router responds first, and records a `route_trace` plus
`assistant_texts` in call metrics. The offline audio-loop test covers a late
short «Нет» transcript; the actual recorded «нет» replayed through Yandex
returned `route: busy`. The relevant offline suite passes (`66 passed`).

Important: the current build has **not** yet been verified in a live call. In
the last live call, before that fix, «Нет» on the availability question was
treated as agreement and the bot went into the party introduction.

## Next action

1. Do not call without an explicit new user confirmation («звони») and the user
   being available at the phone.
2. For a strict deterministic retest, make the staging call, record it,
   transcribe it, and check specifically that the first «Нет» ends with the busy
   branch instead of the party introduction. Inspect `route_trace` and
   `assistant_texts` in the call log.
3. Separately discuss and agree the controlled-improvisation approach below
   before changing the dialogue architecture.

## Why

The deterministic controller is ready offline, but its current build lacks live
evidence for the availability refusal path. The user also asked whether Aurora
can improvise and debate; that is an architectural decision, not a wording
change.

## Open question: can the bot improvise and discuss?

Current build: **no**. The controller chooses a prepared reply and the speech
model only renders it. Controlled improvisation is possible, but it needs a
hybrid rather than a prompt-only model:

- code keeps hard control of stages, refusals, contacts, terminal outcomes and
  the do-not-call rule;
- a text LLM (separate from the speech-to-speech model) generates natural
  wording and discussion inside the current stage;
- facts and statistics may only come from an approved knowledge base (official
  KPRF program and contacts); if a fact is missing, point to the official
  program or regional office instead of inventing;
- the LLM must not promise material benefits, insult, or end the call on its
  own; the code enforces transitions and hard stops;
- prototype text-only first, run adversarial turns, then plug in TTS and test
  live.

Do not simply return to the earlier prompt-only dialogue: it ignored branches
and was unreliable. Improvisation does not solve the audio problem either —
the bot still cannot hear a caller who talks over it (no barge-in/AEC yet).

### Feasibility probe (text-only, same Yandex model)

Two exploratory prompts (a debate question and a refusal) were run with the
same Yandex model in text-only mode, explicit allowed theses and explicit
rules. The wording and discussion were much more alive than the prepared
script. But the model still violated constraints: in a follow-up about why
capitalism is not eternal it introduced an argument about «кризисы
перепроизводства» that was not in the approved list, and on a normal refusal
it offered to end the conversation instead of continuing gently. Therefore
pure LLM improvisation is not safe yet; it needs code-enforced facts,
post-generation checks and code-controlled transitions. This supports the
hybrid approach above rather than simply giving the model the full prompt.

## Useful files

- `core/aurora_dialogue.py`, `core/aurora_yandex.py`
- `scripts/staging_duplex_call.py`, `core/do_not_call.py`
- `tests/unit/test_aurora_dialogue.py`, `tests/unit/test_aurora_yandex.py`
- `tests/unit/test_do_not_call.py`, `tests/integration/test_b07_providers.py`
- `docs/AURORA_KPRF.md`

Run the relevant tests with:

```text
pytest tests/unit/test_aurora_dialogue.py tests/unit/test_aurora_yandex.py \
  tests/unit/test_yandex_duplex_instructions.py tests/unit/test_do_not_call.py \
  tests/integration/test_b07_providers.py -q
```

The staged Yandex call uses `--dialogue aurora`, the
`speech-realtime-max-tts-live/latest` model, voice `sofia`, an explicit
truthful `--number-source`, `--record-dir`, and the persistent
`--do-not-call-file`; keep the existing staging confirmation flags.

## Do not

- Do not call the user's number without fresh explicit consent; no populated
  phone number is stored in this repository.
- Do not change or disable the old v8 service.
- Do not commit `.env`, credentials, real phone numbers, recordings or private
  transcripts.
- Do not add invented facts/statistics or promise money/material benefits for
  joining.
- Do not treat the current build as live-verified.
- Remove temporary remote-access helpers and check for leftover background jobs
  before ending.
