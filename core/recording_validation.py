"""Validate finalized PCM WAV recordings before publishing their paths."""
import wave
from pathlib import Path


def wav_duration(path):
    if not path or not Path(path).is_file():
        raise ValueError("recording file missing")
    with wave.open(str(path), "rb") as wav:
        if wav.getcomptype() != "NONE" or wav.getsampwidth() != 2:
            raise ValueError("recording must be PCM16 WAV")
        if wav.getnchannels() not in (1, 2) or not 8000 <= wav.getframerate() <= 48000:
            raise ValueError("unsupported recording format")
        frames = wav.getnframes()
        data = wav.readframes(frames)
        if frames <= 0 or len(data) != frames * wav.getnchannels() * wav.getsampwidth():
            raise ValueError("truncated or empty recording")
        return frames / wav.getframerate()
