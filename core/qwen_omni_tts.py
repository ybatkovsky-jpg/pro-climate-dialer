"""Staging Qwen3-TTS adapter for vLLM-Omni streaming speech HTTP API.

Input is segmented into bounded phrases; each phrase's PCM is streamed as it
arrives. This is not token-level bidirectional WebSocket synthesis.
Native PCM is 24 kHz. A separate anti-aliasing resampler is required before
connecting to the 8 kHz telephone sink.
"""
import re
from urllib.parse import urlsplit
import aiohttp

from .streaming_contracts import PCMFormat
from .provider_contract import QWEN, http_failure, provider_boundary


async def phrases(text, max_chars=180):
    if not 32 <= max_chars <= 512:
        raise ValueError("invalid phrase limit")
    pending = ""
    async for delta in text:
        if not isinstance(delta, str) or len(delta) > 4096:
            raise ValueError("invalid text delta")
        pending += delta
        while pending:
            # Wait for whitespace after sentence punctuation, so a decimal
            # point split across LLM tokens is not treated as a boundary.
            boundary = re.search(r"[.!?…](?:[»\"”])?\s+", pending)
            if boundary and boundary.end() <= max_chars:
                end = boundary.end()
            elif len(pending) > max_chars:
                end = pending.rfind(" ", 0, max_chars + 1)
                if end <= 0:
                    raise ValueError("speech token exceeds phrase limit")
            else:
                break
            phrase, pending = pending[:end].strip(), pending[end:]
            pending = pending.lstrip()
            if phrase:
                yield phrase
    if pending.strip():
        yield pending.strip()


class QwenOmniStreamingTTS:
    output_format = PCMFormat(sample_rate=24000)
    capabilities = QWEN

    def __init__(self, model, voice, base_url="http://127.0.0.1:8091",
                 timeout_s=30.0, api_key=None, usage=None):
        url = urlsplit(base_url)
        if (url.scheme != "http" or url.hostname not in ("127.0.0.1", "::1")
                or url.username or url.password or url.path not in ("", "/")
                or url.query or url.fragment):
            raise ValueError("TTS staging endpoint must be loopback HTTP")
        if not model or not voice or not 0 < timeout_s <= 120:
            raise ValueError("explicit model, voice and valid timeout required")
        self.endpoint = base_url.rstrip("/") + "/v1/audio/speech"
        self.model = model
        self.voice = voice
        self.timeout_s = timeout_s
        self.usage = usage
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    async def synthesize(self, text):
        timeout = aiohttp.ClientTimeout(total=self.timeout_s, connect=3, sock_read=10)
        with provider_boundary("qwen"):
            async with aiohttp.ClientSession(timeout=timeout, trust_env=False,
                                             headers=self.headers) as session:
                async for phrase in phrases(text):
                    operation = self.usage.begin("qwen_tts") if self.usage is not None else None
                    if operation is not None:
                        operation.set("submitted_characters", len(phrase))
                    payload = {
                        "model": self.model,
                        "voice": self.voice,
                        "input": phrase,
                        "language": "Russian",
                        "stream": True,
                        "stream_format": "audio",
                        "response_format": "pcm",
                    }
                    async with session.post(self.endpoint, json=payload,
                                            allow_redirects=False) as response:
                        if response.status != 200:
                            raise http_failure("qwen", response.status, "tts")
                        media_type = response.headers.get("Content-Type", "").split(";")[0].lower()
                        if media_type not in ("audio/pcm", "audio/raw", "audio/l16", "application/octet-stream"):
                            raise ValueError("unexpected TTS response format")
                        # L16 is network-order by convention, not the PCM16 LE
                        # contract. Reject rather than reinterpret it.
                        if media_type == "audio/l16":
                            raise ValueError("unsupported TTS byte order")
                        tail = b""
                        received = 0
                        async for chunk in response.content.iter_chunked(4096):
                            received += len(chunk)
                            if operation is not None:
                                operation.add("received_pcm_bytes", len(chunk))
                            if received > 24000 * 2 * 120:
                                raise ValueError("TTS phrase exceeds audio limit")
                            data = tail + chunk
                            even = len(data) - len(data) % 2
                            tail = data[even:]
                            if even:
                                yield data[:even]
                        if tail or not received:
                            raise ValueError("invalid or empty TTS PCM stream")
                        if operation is not None:
                            operation.set("received_audio_samples", received // 2)
                            operation.set("sample_rate_hz", 24000)
                            operation.finish()
