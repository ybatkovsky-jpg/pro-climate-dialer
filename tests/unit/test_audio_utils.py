"""
Unit tests for audio utilities.

Tests cover:
- PCM ↔ WAV conversion
- Silence detection
- RMS calculation
- Normalization
- Duration calculation
- Resampling
"""

import struct
import pytest

from core.audio_utils import (
    pcm_to_wav,
    wav_to_pcm,
    calculate_rms,
    detect_silence,
    normalize_audio,
    calculate_duration,
    resample_audio,
)


# ══════════════════════════════════════════════════════════════════════
#  Helpers
# ══════════════════════════════════════════════════════════════════════

def _generate_sine_pcm(
    frequency: int = 440,
    sample_rate: int = 8000,
    duration_sec: float = 0.1,
    amplitude: int = 16000,
) -> bytes:
    """Generate a sine wave as 16-bit PCM bytes."""
    import math
    n_samples = int(sample_rate * duration_sec)
    samples = []
    for i in range(n_samples):
        val = int(amplitude * math.sin(2 * math.pi * frequency * i / sample_rate))
        val = max(-32768, min(32767, val))
        samples.append(val)
    return struct.pack(f"<{len(samples)}h", *samples)


def _generate_silence_pcm(sample_rate: int = 8000, duration_sec: float = 0.1) -> bytes:
    """Generate silence as 16-bit PCM bytes (all zeros)."""
    n_samples = int(sample_rate * duration_sec)
    return struct.pack(f"<{n_samples}h", *([0] * n_samples))


# ══════════════════════════════════════════════════════════════════════
#  Test: PCM ↔ WAV conversion
# ══════════════════════════════════════════════════════════════════════

class TestPcmWavConversion:
    """Tests for PCM to WAV and WAV to PCM conversion."""

    def test_pcm_to_wav_produces_valid_wav(self):
        pcm = _generate_sine_pcm()
        wav = pcm_to_wav(pcm, sample_rate=8000)
        assert len(wav) > len(pcm)  # WAV header adds bytes
        assert wav[:4] == b"RIFF"
        assert wav[8:12] == b"WAVE"

    def test_wav_to_pcm_extracts_audio(self):
        pcm_original = _generate_sine_pcm()
        wav = pcm_to_wav(pcm_original, sample_rate=8000)
        pcm_extracted = wav_to_pcm(wav)
        assert pcm_extracted == pcm_original

    def test_roundtrip_preserves_data(self):
        pcm_original = _generate_sine_pcm(duration_sec=0.05)
        wav = pcm_to_wav(pcm_original)
        pcm_restored = wav_to_pcm(wav)
        assert pcm_original == pcm_restored

    def test_pcm_to_wav_empty_input(self):
        wav = pcm_to_wav(b"")
        assert len(wav) > 0  # Should produce a minimal WAV

    def test_wav_to_pcm_empty_input(self):
        result = wav_to_pcm(b"")
        assert result == b""

    def test_wav_to_pcm_invalid_raises(self):
        with pytest.raises(ValueError):
            wav_to_pcm(b"not a wav file")


# ══════════════════════════════════════════════════════════════════════
#  Test: RMS calculation
# ══════════════════════════════════════════════════════════════════════

class TestRMSCalculation:
    """Tests for RMS volume level calculation."""

    def test_rms_of_silence_is_zero(self):
        pcm = _generate_silence_pcm()
        rms = calculate_rms(pcm)
        assert rms == 0.0

    def test_rms_of_signal_is_positive(self):
        pcm = _generate_sine_pcm()
        rms = calculate_rms(pcm)
        assert rms > 0.0

    def test_rms_of_empty_is_zero(self):
        assert calculate_rms(b"") == 0.0

    def test_rms_increases_with_amplitude(self):
        pcm_quiet = _generate_sine_pcm(amplitude=1000)
        pcm_loud = _generate_sine_pcm(amplitude=16000)
        assert calculate_rms(pcm_loud) > calculate_rms(pcm_quiet)


# ══════════════════════════════════════════════════════════════════════
#  Test: silence detection
# ══════════════════════════════════════════════════════════════════════

class TestSilenceDetection:
    """Tests for silence detection."""

    def test_silence_detected(self):
        pcm = _generate_silence_pcm()
        assert detect_silence(pcm) is True

    def test_signal_not_silence(self):
        pcm = _generate_sine_pcm(amplitude=16000)
        assert detect_silence(pcm) is False

    def test_empty_is_silence(self):
        assert detect_silence(b"") is True

    def test_custom_threshold(self):
        pcm = _generate_sine_pcm(amplitude=100)
        # Very low threshold — even quiet audio is not silence
        assert detect_silence(pcm, threshold_db=-60) is False
        # Very high threshold — everything is silence
        assert detect_silence(pcm, threshold_db=-10) is True


# ══════════════════════════════════════════════════════════════════════
#  Test: normalization
# ══════════════════════════════════════════════════════════════════════

class TestNormalization:
    """Tests for audio normalization."""

    def test_normalization_increases_quiet_audio(self):
        pcm = _generate_sine_pcm(amplitude=1000)
        normalized = normalize_audio(pcm, target_db=-3.0)
        rms_before = calculate_rms(pcm)
        rms_after = calculate_rms(normalized)
        assert rms_after > rms_before

    def test_normalization_preserves_length(self):
        pcm = _generate_sine_pcm()
        normalized = normalize_audio(pcm)
        assert len(normalized) == len(pcm)

    def test_normalization_of_silence_unchanged(self):
        pcm = _generate_silence_pcm()
        normalized = normalize_audio(pcm)
        assert normalized == pcm

    def test_normalization_empty_input(self):
        assert normalize_audio(b"") == b""

    def test_normalization_clips_extreme_gain(self):
        """Gain should be clamped to 10x maximum."""
        pcm = _generate_sine_pcm(amplitude=10)
        normalized = normalize_audio(pcm)
        # Should not crash
        assert len(normalized) == len(pcm)


# ══════════════════════════════════════════════════════════════════════
#  Test: duration calculation
# ══════════════════════════════════════════════════════════════════════

class TestDurationCalculation:
    """Tests for audio duration calculation."""

    def test_duration_of_one_second(self):
        # 8000 samples/sec * 2 bytes/sample = 16000 bytes
        duration = calculate_duration(16000, sample_rate=8000)
        assert abs(duration - 1.0) < 0.001

    def test_duration_of_half_second(self):
        duration = calculate_duration(8000, sample_rate=8000)
        assert abs(duration - 0.5) < 0.001

    def test_duration_zero_bytes(self):
        assert calculate_duration(0) == 0.0

    def test_duration_invalid_rate_raises(self):
        with pytest.raises(ValueError):
            calculate_duration(16000, sample_rate=0)


# ══════════════════════════════════════════════════════════════════════
#  Test: resampling
# ══════════════════════════════════════════════════════════════════════

class TestResampling:
    """Tests for audio resampling."""

    def test_same_rate_returns_same_data(self):
        pcm = _generate_sine_pcm()
        result = resample_audio(pcm, 8000, 8000)
        assert result == pcm

    def test_upsampling_increases_length(self):
        pcm = _generate_sine_pcm(duration_sec=0.05)
        result = resample_audio(pcm, 8000, 16000)
        # 2x upsampling should roughly double the byte count
        assert len(result) > len(pcm) * 1.5

    def test_downsampling_decreases_length(self):
        pcm = _generate_sine_pcm(duration_sec=0.05)
        result = resample_audio(pcm, 16000, 8000)
        assert len(result) < len(pcm)

    def test_empty_input_returns_empty(self):
        assert resample_audio(b"", 8000, 16000) == b""

    def test_invalid_rate_raises(self):
        with pytest.raises(ValueError):
            resample_audio(_generate_sine_pcm(), 0, 8000)
