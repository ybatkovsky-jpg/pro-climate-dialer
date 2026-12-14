# Streaming voice architecture — owner-approved direction

## Decision
Retain the existing Telphin/FreeSWITCH deployment and commercial logic. Keep
Yandex Realtime as a baseline and fallback candidate. Benchmark a modular
local pipeline (T-one streaming STT, Qwen LLM, Qwen3-TTS candidate) on the
existing RTX 3090 24 GB / 64 GB RAM host. Actual GPU availability, throughput,
model licenses and real-call latency remain unverified.

## Non-negotiable
- Streaming inbound audio, partial/final recognition, incremental LLM output,
  bounded incremental speech synthesis and playback before full utterance ends.
- Never confuse streaming HTTP receipt into a completed WAV file with live playback.
- Separate spoken text from validated structured tool calls, intent and CRM actions.
- Do not let untrusted caller speech or model output directly execute tools.
- Keep PCM format explicit; telephony boundary is signed PCM16 LE, mono, 8 kHz.
  Provider-native rates require explicit resampling, not relabeling.
- Preserve partial samples, bound buffers, use backpressure and cancellation.
- Interruptions must cancel generation/synthesis and flush actual media output;
  local task cancellation alone does not establish audible interruption.
- No silent automatic provider switching in a live conversation. Select an
  approved healthy profile before the next call; do not retry an uncertain call.
- Fail closed on missing media route, unapproved model/license, unknown
  tariff, unavailable provider or unresolved session ownership.

## Work plan
1. Define independent streaming STT, LLM, TTS and media sink contracts.
2. Build offline fake providers and prove first PCM reaches the sink before
   the complete text/PCM is generated. Test cancellation, error and backpressure.
3. Implement actual provider adapters, starting with documented local STT
   and Ollama streaming. Verify TTS supports incremental playable output.
4. Benchmark baseline and candidates on identical authorized Russian 8 kHz
   speech samples. No customer data or paid calls in CI.
5. Connect verified media adapter to an isolated staging agent.
6. Compare accuracy (WER), first audio, end-to-end audible P50/P95/P99,
   interruption time, GPU/RAM peak, real-time factor, concurrency and costs.
7. Only then choose primary and backup profiles and request release approval.

## Provisional acceptance targets
- P95 end-of-speech to audible response <= 1500 ms.
- Audible barge-in <= 250 ms, no unexplained PCM loss.
- No duplicate CRM effects or unverified prices/commitments.
- Measure capacity at 1, 2 and 4 concurrent calls; do not promise concurrency.
- Record provider usage and actual billing, including telephony, GPU power,
  hosting, licensing, model tokens and operations. No estimated saving is a
  verified operating cost.

## Boundaries
The prototype is not wired to live outbound calls. No provider credentials,
cloud balance, deployed agent version or actual hardware performance confirmed.
No changes to main, live telephony, or deployment without approval.
