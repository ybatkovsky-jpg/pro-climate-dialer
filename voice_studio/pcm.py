"""Offline F08 PCM conversion and deterministic signal QC."""
from array import array
from dataclasses import dataclass
from io import BytesIO
import math
import sys

RATE = 8000
MAX_SAMPLES = RATE * 60
DECODER_VERSION = "16.0.1"

class DecoderUnavailable(RuntimeError):
    pass

class DecodeInvalid(ValueError):
    pass

@dataclass(frozen=True)
class PCM:
    data: bytes
    duration_ms: int

def decode(data: bytes, media_type: str) -> PCM:
    try:
        import av
    except (ImportError, OSError) as exc:
        raise DecoderUnavailable("PyAV unavailable; install pinned requirements") from exc
    if av.__version__ != DECODER_VERSION or not av.library_versions.get("libavcodec"):
        raise DecoderUnavailable("Unexpected PyAV/FFmpeg version")
    formats = {"audio/wav": ("wav", "pcm_s16le"), "audio/webm": ("webm", "opus")}
    if media_type not in formats or not 0 < len(data) <= 20 * 1024 * 1024:
        raise DecodeInvalid("invalid input")
    fmt, codec = formats[media_type]
    result = bytearray()
    def append(frame):
        if frame.format.name != "s16" or frame.layout.name != "mono" or frame.sample_rate != RATE:
            raise DecodeInvalid("unexpected PCM format")
        if len(result) + frame.samples * 2 > MAX_SAMPLES * 2:
            raise DecodeInvalid("duration exceeds limit")
        chunk = bytes(frame.planes[0])[:frame.samples * 2]
        if len(chunk) != frame.samples * 2:
            raise DecodeInvalid("incomplete PCM")
        if sys.byteorder != "little":
            values = array("h", chunk)
            values.byteswap()
            chunk = values.tobytes()
        result.extend(chunk)
    try:
        with av.open(BytesIO(data), mode="r", format=fmt) as container:
            streams = list(container.streams)
            if len(streams) != 1 or streams[0].type != "audio" or streams[0].codec_context.name != codec:
                raise DecodeInvalid("unexpected stream or codec")
            resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
            for frame in container.decode(streams[0]):
                for out in resampler.resample(frame):
                    append(out)
            for out in resampler.resample(None):
                append(out)
    except (av.error.FFmpegError, OSError, EOFError) as exc:
        raise DecodeInvalid("audio decode failed") from exc
    if not result:
        raise DecodeInvalid("empty PCM")
    return PCM(bytes(result), len(result) * 1000 // (2 * RATE))

def quality(data: bytes) -> dict:
    """Versioned thresholds, expressed in integer PCM units and sample ratios."""
    if not data or len(data) % 2 or len(data) > MAX_SAMPLES * 2:
        return {"qc_state": "failed", "reasons": ["format"], "policy": "f08-v1"}
    samples = array("h", data)
    if sys.byteorder != "little":
        samples.byteswap()
    count = len(samples)
    duration = count * 1000 // RATE
    peak = max(abs(x) for x in samples)
    rms = math.sqrt(sum(x*x for x in samples) / count)
    quiet = sum(abs(x) <= 128 for x in samples) / count
    clipped = sum(abs(x) >= 32760 for x in samples) / count
    reasons = []
    if duration < 300:
        reasons.append("too_short")
    if rms < 200 or quiet >= 0.98:
        reasons.append("silence")
    if clipped >= 0.005:
        reasons.append("clipping")
    if peak < 512:
        reasons.append("low_peak")
    return {"policy": "f08-v1", "qc_state": "failed" if reasons else "passed",
            "reasons": reasons, "duration_ms": duration, "sample_count": count,
            "peak": peak, "rms": round(rms, 3), "silence_ratio": round(quiet, 6),
            "clipping_ratio": round(clipped, 6), "sample_rate": RATE,
            "channels": 1, "format": "pcm_s16le"}
