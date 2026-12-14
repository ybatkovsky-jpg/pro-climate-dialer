"""Single-utterance benchmark, without SIP, CRM or external side effects."""
import asyncio
import time
from contextlib import aclosing
from .streaming_contracts import TELEPHONY_PCM
from .streaming_turn import stream_turn


async def benchmark_turn(stt, llm, tts, audio, *, timeout_s=90, max_audio_s=60):
    """Measure an already-delimited utterance, not conversational endpointing.

    The output sink counts bytes rather than playing audio. Its first-write
    latency is NOT audible telephone latency. No transcripts are returned.
    """
    if stt.input_format != TELEPHONY_PCM:
        raise ValueError("STT must accept telephone PCM")
    if not 0 < timeout_s <= 300 or not 0 < max_audio_s <= 120:
        raise ValueError("invalid benchmark limits")
    started = time.monotonic()
    marks = {}
    counts = {"input_bytes": 0, "output_bytes": 0, "final_phrases": 0}

    def mark(name):
        marks.setdefault(name, time.monotonic())

    async def measured_audio():
        try:
            async for chunk in audio:
                if not isinstance(chunk, bytes) or len(chunk) > 65536:
                    raise ValueError("invalid input chunk")
                counts["input_bytes"] += len(chunk)
                if counts["input_bytes"] > max_audio_s * 16000:
                    raise ValueError("input duration limit exceeded")
                if chunk:
                    mark("first_input")
                    yield chunk
            mark("input_end")
            if counts["input_bytes"] % 2:
                raise ValueError("truncated input sample")
        finally:
            close = getattr(audio, "aclose", None)
            if close is not None:
                await close()

    class MeasuredLLM:
        async def generate(self, transcript):
            async with aclosing(llm.generate(transcript)) as stream:
                async for delta in stream:
                    if delta.text:
                        mark("first_text")
                    yield delta
            mark("llm_end")

    class MeasuredTTS:
        output_format = tts.output_format
        async def synthesize(self, text):
            async with aclosing(tts.synthesize(text)) as stream:
                async for pcm in stream:
                    if pcm:
                        mark("first_tts_pcm")
                    yield pcm
            mark("tts_end")

    class CountingSink:
        input_format = TELEPHONY_PCM
        async def write(self, pcm):
            if counts["output_bytes"] + len(pcm) > 120 * 16000:
                raise ValueError("output duration limit exceeded")
            mark("first_sink_write")
            counts["output_bytes"] += len(pcm)
        async def flush(self):
            counts["output_bytes"] = 0

    async def run():
        parts = []
        chars = 0
        async with aclosing(measured_audio()) as source:
            async with aclosing(stt.recognize(source)) as recognition:
                async for item in recognition:
                    if item.final and item.text.strip():
                        mark("first_final_phrase")
                        chars += len(item.text) + 1
                        if chars > 4000:
                            raise ValueError("transcript limit exceeded")
                        parts.append(item.text.strip())
                        counts["final_phrases"] += 1
        if not counts["input_bytes"] or "input_end" not in marks:
            raise ValueError("input not fully consumed")
        if not parts:
            raise ValueError("no recognized speech")
        mark("stt_end")
        await stream_turn(MeasuredLLM(), MeasuredTTS(), CountingSink(), " ".join(parts))
        if not counts["output_bytes"]:
            raise ValueError("no output audio")
        mark("turn_end")

    await asyncio.wait_for(run(), timeout_s)
    def elapsed(end, begin=None):
        if end not in marks or (begin is not None and begin not in marks):
            return None
        return round((marks[end] - (marks[begin] if begin else started)) * 1000, 3)

    return {
        "input_audio_s": counts["input_bytes"] / 16000,
        "output_audio_s": counts["output_bytes"] / 16000,
        "final_phrases": counts["final_phrases"],
        "first_final_phrase_ms": elapsed("first_final_phrase", "first_input"),
        "stt_tail_ms": elapsed("stt_end", "input_end"),
        "llm_first_text_ms": elapsed("first_text", "stt_end"),
        "tts_first_pcm_from_first_text_ms": elapsed("first_tts_pcm", "first_text"),
        "end_input_to_first_sink_ms": elapsed("first_sink_write", "input_end"),
        "total_ms": elapsed("turn_end"),
        "output_mode": "count_only_not_audible",
    }
