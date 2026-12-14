"""Staging adapter for upstream T-one StreamingCTCPipeline.

Upstream contract verified at 3c5b6c015038173840e62cea99e10cdb1c759116.
Load model artifacts explicitly before constructing this adapter.
One instance owns one pipeline and permits one recognition session at a time.
"""
import asyncio

from .streaming_contracts import TELEPHONY_PCM, Recognition
from .provider_contract import TONE


class ToneStreamingSTT:
    input_format = TELEPHONY_PCM
    capabilities = TONE
    chunk_bytes = 4800  # 2400 PCM16 samples / 300 ms

    def __init__(self, pipeline, inference_timeout_s=5.0, usage=None):
        if getattr(pipeline, "CHUNK_SIZE", None) != 2400:
            raise ValueError("unexpected T-one chunk size")
        if not 0 < inference_timeout_s <= 30:
            raise ValueError("invalid inference timeout")
        self.pipeline = pipeline
        self.timeout_s = inference_timeout_s
        self.usage = usage
        self._active = False
        self._quarantined = False

    async def _invoke(self, fn, *args):
        # Native inference must never run on the telephony event loop.
        # Executor future is not a detached asyncio Task. A native worker may
        # still run after cancellation; quarantine prevents unsafe reuse.
        task = asyncio.get_running_loop().run_in_executor(None, fn, *args)
        try:
            return await asyncio.wait_for(asyncio.shield(task), self.timeout_s)
        except (asyncio.CancelledError, asyncio.TimeoutError):
            # A native inference thread cannot be forcibly stopped. Never reuse
            # this pipeline after a timeout/cancellation during inference.
            self._quarantined = True
            def observe(done):
                if not done.cancelled():
                    done.exception()
            task.add_done_callback(observe)
            raise

    async def recognize(self, audio):
        if self._active or self._quarantined:
            raise RuntimeError("T-one pipeline unavailable")
        import numpy as np
        self._active = True
        state = None
        pending = bytearray()

        def convert(raw):
            return np.frombuffer(raw, dtype="<i2").astype(np.int32)

        async def forward(raw):
            nonlocal state
            phrases, state = await self._invoke(self.pipeline.forward, convert(raw), state)
            if operation is not None:
                operation.add("successful_inference_chunks", 1)
            return phrases

        try:
            operation = self.usage.begin("tone_stt") if self.usage is not None else None
            if operation is not None:
                operation.set("input_pcm_bytes", 0)
                operation.set("successful_inference_chunks", 0)
            # T-one is trained with a leading 300 ms silence pad.
            for phrase in await forward(bytes(self.chunk_bytes)):
                if phrase.text.strip():
                    yield Recognition(phrase.text, final=True)

            async for chunk in audio:
                if not isinstance(chunk, bytes) or len(chunk) > 65536:
                    raise ValueError("invalid or oversized PCM input")
                if operation is not None:
                    operation.add("input_pcm_bytes", len(chunk))
                pending.extend(chunk)
                while len(pending) >= self.chunk_bytes:
                    raw = bytes(pending[:self.chunk_bytes])
                    del pending[:self.chunk_bytes]
                    for phrase in await forward(raw):
                        if phrase.text.strip():
                            yield Recognition(phrase.text, final=True)

            if len(pending) % 2:
                raise ValueError("truncated PCM16 sample")
            if pending:
                raw = bytes(pending).ljust(self.chunk_bytes, bytes((0,)))
                for phrase in await forward(raw):
                    if phrase.text.strip():
                        yield Recognition(phrase.text, final=True)

            phrases, _ = await self._invoke(self.pipeline.finalize, state)
            if operation is not None:
                operation.add("successful_inference_chunks", 1)
                operation.set("sample_rate_hz", 8000)
                operation.finish()
            for phrase in phrases:
                if phrase.text.strip():
                    yield Recognition(phrase.text, final=True)
        finally:
            self._active = False
