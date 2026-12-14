"""
Audio Utilities — PCM conversion, resampling, volume, silence detection.

All audio in the pipeline is PCM 16-bit LE 8kHz mono.
Yandex Realtime API expects the same format.
FreeSWITCH FIFO pipes accept the same format.
"""

import asyncio
import io
import logging
import math
import os
import struct
import wave
from typing import Optional

logger = logging.getLogger(__name__)

# Audio constants
SAMPLE_RATE = 8000
SAMPLE_WIDTH = 2  # 16-bit = 2 bytes
CHANNELS = 1
CHUNK_DURATION_MS = 20  # 20ms chunks
CHUNK_SIZE = int(SAMPLE_RATE * CHUNK_DURATION_MS / 1000) * SAMPLE_WIDTH  # 320 bytes
SILENCE_THRESHOLD = int(os.getenv("SILENCE_THRESHOLD_DB", "-40"))  # dB


def pcm_to_wav(pcm_data: bytes, sample_rate: int = SAMPLE_RATE,
               channels: int = CHANNELS, sample_width: int = SAMPLE_WIDTH) -> bytes:
    """Convert raw PCM bytes to WAV format (in memory)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sample_width)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_data)
    return buf.getvalue()


def wav_to_pcm(wav_data: bytes) -> bytes:
    """Extract complete uncompressed WAV frames; reject damaged headers/data."""
    if not wav_data:
        return b""
    try:
        with wave.open(io.BytesIO(wav_data), "rb") as wf:
            expected = wf.getnframes() * wf.getsampwidth() * wf.getnchannels()
            pcm = wf.readframes(wf.getnframes())
            if len(pcm) != expected:
                raise ValueError("truncated WAV frames")
            return pcm
    except (wave.Error, EOFError, struct.error) as exc:
        raise ValueError("invalid WAV data") from exc


def resample_16k_to_8k(pcm_16k: bytes) -> bytes:
    """
    Downsample 16kHz PCM to 8kHz by dropping every other sample.
    Simple 2:1 decimation — acceptable for voice.
    """
    # Reject partial PCM samples, rather than silently misaligning audio.
    if len(pcm_16k) % 2:
        raise ValueError("incomplete PCM16 sample")
    num_samples = len(pcm_16k) // 2
    if num_samples % 2 != 0:
        pcm_16k = pcm_16k[:-2]  # trim to even
        num_samples -= 1

    # Unpack all 16-bit samples
    samples = struct.unpack(f"<{num_samples}h", pcm_16k)

    # Keep every other sample
    downsampled = samples[::2]

    # Pack back
    return struct.pack(f"<{len(downsampled)}h", *downsampled)


def resample_8k_to_16k(pcm_8k: bytes) -> bytes:
    """
    Upsample 8kHz PCM to 16kHz by linear interpolation.
    """
    if len(pcm_8k) % 2:
        raise ValueError("incomplete PCM16 sample")
    num_samples = len(pcm_8k) // 2
    if num_samples == 0:
        return b""

    samples = struct.unpack(f"<{num_samples}h", pcm_8k)

    # Linear interpolation: insert average between each pair
    upsampled = []
    for i in range(num_samples - 1):
        upsampled.append(samples[i])
        upsampled.append((samples[i] + samples[i + 1]) // 2)
    upsampled.extend((samples[-1], samples[-1]))

    return struct.pack(f"<{len(upsampled)}h", *upsampled)


def calculate_rms(pcm_data: bytes) -> float:
    """Calculate RMS (Root Mean Square) of PCM audio."""
    if len(pcm_data) % 2:
        raise ValueError("incomplete PCM16 sample")
    if not pcm_data:
        return 0.0
    num_samples = len(pcm_data) // 2
    samples = struct.unpack(f"<{num_samples}h", pcm_data)
    if not samples:
        return 0.0
    sum_sq = sum(s * s for s in samples)
    return math.sqrt(sum_sq / num_samples)


def rms_to_db(rms: float) -> float:
    """Convert RMS to decibels."""
    if rms <= 0:
        return -96.0
    # Reference: max 16-bit value = 32768
    return 20 * math.log10(rms / 32768.0)


def is_silence(pcm_data: bytes, threshold_db: float = SILENCE_THRESHOLD) -> bool:
    """Check if PCM audio is silence based on dB threshold."""
    rms = calculate_rms(pcm_data)
    db = rms_to_db(rms)
    return db < threshold_db


def generate_silence(duration_ms: int, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Generate silence PCM data for a given duration."""
    if type(sample_rate) is not int or sample_rate <= 0 or duration_ms < 0:
        raise ValueError("invalid silence duration or sample rate")
    num_samples = int(sample_rate * duration_ms / 1000)
    return b"\x00\x00" * num_samples


def adjust_volume(pcm_data: bytes, factor: float) -> bytes:
    """
    Adjust PCM audio volume by a factor.
    factor < 1.0 = quieter, factor > 1.0 = louder.
    Clips to 16-bit range to prevent overflow.
    """
    if len(pcm_data) % 2:
        raise ValueError("incomplete PCM16 sample")
    if not math.isfinite(factor) or factor < 0:
        raise ValueError("invalid volume factor")
    if factor == 1.0:
        return pcm_data

    num_samples = len(pcm_data) // 2
    samples = struct.unpack(f"<{num_samples}h", pcm_data)

    adjusted = []
    for s in samples:
        new_val = int(s * factor)
        # Clip to 16-bit range
        new_val = max(-32768, min(32767, new_val))
        adjusted.append(new_val)

    return struct.pack(f"<{len(adjusted)}h", *adjusted)


def trim_leading_silence(pcm_data: bytes, threshold_db: float = SILENCE_THRESHOLD,
                         chunk_ms: int = 10) -> bytes:
    """Trim leading silence from PCM data."""
    chunk_samples = int(SAMPLE_RATE * chunk_ms / 1000) * SAMPLE_WIDTH
    offset = 0
    while offset + chunk_samples <= len(pcm_data):
        chunk = pcm_data[offset:offset + chunk_samples]
        if not is_silence(chunk, threshold_db):
            break
        offset += chunk_samples
    return pcm_data[offset:]


def trim_trailing_silence(pcm_data: bytes, threshold_db: float = SILENCE_THRESHOLD,
                          chunk_ms: int = 10) -> bytes:
    """Trim trailing silence from PCM data."""
    chunk_samples = int(SAMPLE_RATE * chunk_ms / 1000) * SAMPLE_WIDTH
    offset = len(pcm_data)
    while offset - chunk_samples >= 0:
        chunk = pcm_data[offset - chunk_samples:offset]
        if not is_silence(chunk, threshold_db):
            break
        offset -= chunk_samples
    return pcm_data[:offset]


def concat_pcm(*chunks: bytes) -> bytes:
    """Concatenate multiple PCM byte arrays."""
    return b"".join(chunks)


def split_into_chunks(pcm_data: bytes, chunk_size: int = CHUNK_SIZE) -> list[bytes]:
    """Split PCM data into fixed-size chunks (default 20ms)."""
    return [pcm_data[i:i + chunk_size] for i in range(0, len(pcm_data), chunk_size)]


def add_pause_before(pcm_data: bytes, pause_ms: int = 200) -> bytes:
    """Add a silence pause before the audio data."""
    silence = generate_silence(pause_ms)
    return silence + pcm_data


def add_pause_after(pcm_data: bytes, pause_ms: int = 300) -> bytes:
    """Add a silence pause after the audio data."""
    silence = generate_silence(pause_ms)
    return pcm_data + silence


def detect_speech_start(pcm_chunks: list[bytes],
                        threshold_db: float = SILENCE_THRESHOLD,
                        min_speech_chunks: int = 3) -> int:
    """
    Detect the index of the first speech chunk in a list of PCM chunks.

    Returns -1 if no speech detected.
    Requires min_speech_chunks consecutive non-silent chunks to confirm.
    """
    speech_count = 0
    for i, chunk in enumerate(pcm_chunks):
        if not is_silence(chunk, threshold_db):
            speech_count += 1
            if speech_count >= min_speech_chunks:
                return i - speech_count + 1
        else:
            speech_count = 0
    return -1


async def async_read_pcm_file(filepath: str, chunk_size: int = CHUNK_SIZE) -> bytes:
    """Read a PCM/WAV file and return raw PCM data."""
    loop = asyncio.get_running_loop()
    data = await loop.run_in_executor(None, lambda: open(filepath, "rb").read())

    if filepath.endswith(".wav"):
        return wav_to_pcm(data)
    return data


async def async_write_pcm_file(filepath: str, pcm_data: bytes,
                               as_wav: bool = True):
    """Write PCM data to a file (WAV format by default)."""
    os.makedirs(os.path.dirname(filepath) or ".", exist_ok=True)
    data = pcm_to_wav(pcm_data) if as_wav else pcm_data
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, lambda: open(filepath, "wb").write(data))
