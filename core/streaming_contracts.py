"""Provider-neutral streaming interfaces. No network or telephony side effects."""
from dataclasses import dataclass
from typing import AsyncIterator, Protocol


@dataclass(frozen=True)
class PCMFormat:
    sample_rate: int = 8000
    channels: int = 1
    sample_width: int = 2
    byte_order: str = "little"

    def __post_init__(self):
        if self.sample_rate <= 0 or self.channels != 1 or self.sample_width != 2 or self.byte_order != "little":
            raise ValueError("only mono signed PCM16 LE supported")


TELEPHONY_PCM = PCMFormat()


@dataclass(frozen=True)
class Recognition:
    text: str
    final: bool


@dataclass(frozen=True)
class SpokenDelta:
    """Only speakable text; structured actions use a separate validated channel."""
    text: str


class StreamingSTT(Protocol):
    input_format: PCMFormat

    def recognize(self, audio: AsyncIterator[bytes]) -> AsyncIterator[Recognition]: ...


class StreamingLLM(Protocol):
    def generate(self, transcript: str) -> AsyncIterator[SpokenDelta]: ...


class StreamingTTS(Protocol):
    output_format: PCMFormat

    def synthesize(self, text: AsyncIterator[str]) -> AsyncIterator[bytes]: ...


class MediaSink(Protocol):
    input_format: PCMFormat

    async def write(self, pcm: bytes) -> None: ...

    async def flush(self) -> None:
        """Discard actual queued output; must not merely clear Python buffers."""
        ...
