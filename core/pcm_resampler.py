"""Stateful streaming 24 kHz to 8 kHz PCM16 adapter.

A causal, windowed-sinc FIR low-pass filter suppresses aliasing before
integer decimation. Filter history, decimation phase and partial samples
survive arbitrary transport boundaries. No WAV files or full-utterance buffer.
"""
from contextlib import aclosing

from .streaming_contracts import PCMFormat, TELEPHONY_PCM
from .provider_contract import TELEPHONE_TTS


class PCM24To8:
    def __init__(self):
        import numpy as np
        self.np = np
        # 121 taps, 3.2 kHz cutoff, Hamming window at 24 kHz.
        # Group delay is 60 input samples (2.5 ms).
        n = np.arange(121, dtype=np.float64) - 60
        cutoff = 3200 / 24000
        taps = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(121)
        self.taps = taps / taps.sum()
        self.history = np.zeros(120, dtype=np.float64)
        self.phase = 0
        self.tail = b""
        self.finished = False

    def feed(self, pcm):
        if self.finished:
            raise RuntimeError("resampler finished")
        if not isinstance(pcm, bytes) or len(pcm) > 65536:
            raise ValueError("invalid or oversized PCM chunk")
        np = self.np
        data = self.tail + pcm
        even = len(data) - len(data) % 2
        self.tail = data[even:]
        if not even:
            return b""
        samples = np.frombuffer(data[:even], dtype="<i2").astype(np.float64)
        padded = np.concatenate((self.history, samples))
        filtered = np.convolve(padded, self.taps, mode="valid")
        self.history = padded[-120:].copy()
        start = (-self.phase) % 3
        self.phase = (self.phase + len(samples)) % 3
        output = np.clip(np.rint(filtered[start::3]), -32768, 32767)
        return output.astype("<i2").tobytes()

    def finish(self):
        if self.finished:
            raise RuntimeError("resampler finished")
        self.finished = True
        if self.tail:
            raise ValueError("truncated PCM16 sample")
        # No zero-padding tail: preserve input duration (rounded up to a
        # telephone sample), accepting the fixed FIR group delay.
        return b""


class TelephoneTTS:
    output_format = TELEPHONY_PCM
    capabilities = TELEPHONE_TTS

    def __init__(self, source):
        if source.output_format != PCMFormat(sample_rate=24000):
            raise ValueError("expected native 24 kHz mono PCM16 LE")
        self.source = source

    async def synthesize(self, text):
        converter = PCM24To8()
        async with aclosing(self.source.synthesize(text)) as audio:
            async for chunk in audio:
                result = converter.feed(chunk)
                if result:
                    yield result
        converter.finish()
