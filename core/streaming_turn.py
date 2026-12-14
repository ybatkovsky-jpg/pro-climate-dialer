"""Single-turn streaming playback prototype; no live telephony wiring."""
import asyncio
from contextlib import aclosing
from .streaming_contracts import TELEPHONY_PCM, SpokenDelta
from .pipeline_diagnostics import record_secondary_failure


async def stream_turn(llm, tts, sink, transcript):
    """Stream text into TTS and PCM into a backpressured sink.

    Providers must return async generators with cooperative cancellation.
    Only a trusted, validated spoken-text channel may enter this function.
    The sink must provide a real flush before production use.
    """
    if tts.output_format != TELEPHONY_PCM or sink.input_format != TELEPHONY_PCM:
        raise ValueError("explicit resampling adapter required")

    async def speakable_text():
        async with aclosing(llm.generate(transcript)) as deltas:
            async for delta in deltas:
                if not isinstance(delta, SpokenDelta) or not isinstance(delta.text, str):
                    raise TypeError("expected spoken text delta")
                if delta.text:
                    yield delta.text

    tail = b""
    try:
        async with aclosing(speakable_text()) as text:
            async with aclosing(tts.synthesize(text)) as audio:
                async for chunk in audio:
                    if not isinstance(chunk, bytes):
                        raise TypeError("expected PCM bytes")
                    # Preserve a split 16-bit sample across transport chunks.
                    data = tail + chunk
                    even = len(data) - len(data) % 2
                    tail = data[even:]
                    for offset in range(0, even, 320):
                        await asyncio.wait_for(sink.write(data[offset:min(offset+320, even)]), 2)
        if tail:
            raise ValueError("truncated PCM sample")
    except asyncio.CancelledError:
        # A barge-in may proceed only after a confirmed flush.
        await asyncio.wait_for(sink.flush(), 2)
        raise
    except Exception as primary:
        try:
            await asyncio.wait_for(sink.flush(), 2)
        except Exception as cleanup:
            record_secondary_failure(primary, "playback_flush", cleanup)
        raise
