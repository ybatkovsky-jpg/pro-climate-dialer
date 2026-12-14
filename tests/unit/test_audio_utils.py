"""
Unit tests for audio utilities.

Tests cover:
- PCM ↔ WAV conversion
- Silence detection
- RMS calculation
- Volume adjustment
- Silence duration
- Resampling
"""

import struct
import pytest

from core.audio_utils import (
    pcm_to_wav,
    wav_to_pcm,
    calculate_rms,
    is_silence,
    adjust_volume,
    generate_silence,
    resample_8k_to_16k,
    resample_16k_to_8k,
    rms_to_db,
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
        assert is_silence(pcm) is True

    def test_signal_not_silence(self):
        pcm = _generate_sine_pcm(amplitude=16000)
        assert is_silence(pcm) is False

    def test_empty_is_silence(self):
        assert is_silence(b"") is True

    def test_custom_threshold(self):
        pcm = _generate_sine_pcm(amplitude=100)
        # Very low threshold — even quiet audio is not silence
        assert is_silence(pcm, threshold_db=-60) is False
        # Very high threshold — everything is silence
        assert is_silence(pcm, threshold_db=-10) is True


# ══════════════════════════════════════════════════════════════════════
#  Test: volume adjustment
# ══════════════════════════════════════════════════════════════════════

class TestVolumeAdjustment:
    """Tests for the active explicit volume adjustment API."""

    def test_volume_increases_quiet_audio(self):
        pcm = _generate_sine_pcm(amplitude=1000)
        normalized = adjust_volume(pcm, 2.0)
        rms_before = calculate_rms(pcm)
        rms_after = calculate_rms(normalized)
        assert rms_after > rms_before

    def test_normalization_preserves_length(self):
        pcm = _generate_sine_pcm()
        normalized = adjust_volume(pcm, 2.0)
        assert len(normalized) == len(pcm)

    def test_normalization_of_silence_unchanged(self):
        pcm = _generate_silence_pcm()
        normalized = adjust_volume(pcm, 2.0)
        assert normalized == pcm

    def test_normalization_empty_input(self):
        assert adjust_volume(b"", 2.0) == b""

    def test_normalization_clips_extreme_gain(self):
        """Extreme gain clips to PCM16 limits without wrapping."""
        pcm = struct.pack("<2h", 20000, -20000)
        assert struct.unpack("<2h", adjust_volume(pcm, 10.0)) == (32767, -32768)


# ══════════════════════════════════════════════════════════════════════
#  Test: duration calculation
# ══════════════════════════════════════════════════════════════════════

class TestSilenceDuration:
    def test_one_second(self):
        assert len(generate_silence(1000, 8000)) == 16000

    def test_half_second(self):
        assert len(generate_silence(500, 8000)) == 8000

    def test_zero_duration(self):
        assert generate_silence(0) == b""

    @pytest.mark.parametrize("rate", [0, -8000])
    def test_invalid_rate(self, rate):
        with pytest.raises(ValueError):
            generate_silence(1000, rate)


class TestResampling:
    def test_upsampling_preserves_duration(self):
        pcm = _generate_sine_pcm(duration_sec=0.05)
        result = resample_8k_to_16k(pcm)
        assert len(result) == 2 * len(pcm)
        assert result[::4] == pcm[::2]

    def test_downsampling_preserves_duration(self):
        pcm = _generate_sine_pcm(sample_rate=16000, duration_sec=0.05)
        result = resample_16k_to_8k(pcm)
        assert len(result) == len(pcm) // 2

    def test_exact_roundtrip_on_sample_grid(self):
        pcm = struct.pack("<3h", 100, -500, 2000)
        assert resample_16k_to_8k(resample_8k_to_16k(pcm)) == pcm

    def test_empty_input(self):
        assert resample_8k_to_16k(b"") == b""
        assert resample_16k_to_8k(b"") == b""

    @pytest.mark.parametrize("convert", [resample_8k_to_16k, resample_16k_to_8k, calculate_rms])
    def test_partial_sample_rejected(self, convert):
        with pytest.raises(ValueError):
            convert(b"\x00")


def test_truncated_wav_rejected():
    with pytest.raises(ValueError):
        wav_to_pcm(pcm_to_wav(_generate_sine_pcm())[:-2])


@pytest.mark.parametrize("factor", [-1, float("nan"), float("inf")])
def test_invalid_volume_factor(factor):
    with pytest.raises(ValueError):
        adjust_volume(b"\x00\x00", factor)


def test_decibel_reference():
    assert rms_to_db(32768) == 0.0
    assert rms_to_db(0) <= -90
