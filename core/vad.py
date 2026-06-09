"""
VAD — Voice Activity Detection.

Uses server-side VAD from Yandex Realtime API as the primary detector.
Provides a client-side fallback for cases where we need local VAD
(e.g., detecting that the caller is still speaking before TTS starts).

Client-side VAD uses simple energy-based detection on PCM chunks.
"""

import logging
import os
from typing import Optional
from dataclasses import dataclass

from .audio_utils import calculate_rms, rms_to_db, CHUNK_SIZE

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
VAD_SPEECH_DB = float(os.getenv("VAD_SPEECH_DB", "-35"))  # dB threshold for speech
VAD_SILENCE_DB = float(os.getenv("VAD_SILENCE_DB", "-45"))  # dB threshold for silence
VAD_HANGOVER_FRAMES = int(os.getenv("VAD_HANGOVER_FRAMES", "10"))  # ~200ms hangover
VAD_MIN_SPEECH_FRAMES = int(os.getenv("VAD_MIN_SPEECH_FRAMES", "3"))  # ~60ms minimum


@dataclass
class VADState:
    """Mutable VAD state."""
    is_speech: bool = False
    speech_frames: int = 0
    silence_frames: int = 0
    total_speech_frames: int = 0
    total_silence_frames: int = 0
    in_utterance: bool = False
    utterance_start_frame: int = 0
    frame_count: int = 0


class EnergyVAD:
    """
    Simple energy-based Voice Activity Detector.

    Uses RMS energy in dB with hysteresis (different thresholds for
    speech onset vs. speech offset) and a hangover timer to avoid
    cutting off the tail of utterances.

    This is a FALLBACK — the primary VAD is server-side in Yandex Realtime.
    """

    def __init__(
        self,
        speech_db: float = VAD_SPEECH_DB,
        silence_db: float = VAD_SILENCE_DB,
        hangover_frames: int = VAD_HANGOVER_FRAMES,
        min_speech_frames: int = VAD_MIN_SPEECH_FRAMES,
    ):
        self._speech_db = speech_db
        self._silence_db = silence_db
        self._hangover_frames = hangover_frames
        self._min_speech_frames = min_speech_frames
        self._state = VADState()
        self._hangover_counter = 0

    def reset(self):
        """Reset VAD state (e.g., at the start of a new call)."""
        self._state = VADState()
        self._hangover_counter = 0

    def process_chunk(self, pcm_data: bytes) -> bool:
        """
        Process a PCM chunk and return True if speech is detected.

        Args:
            pcm_data: PCM 16-bit LE 8kHz mono audio chunk (typically 20ms = 320 bytes)

        Returns:
            True if the chunk contains speech, False otherwise.
        """
        if len(pcm_data) < 2:
            return False

        self._state.frame_count += 1

        # Calculate energy
        rms = calculate_rms(pcm_data)
        db = rms_to_db(rms)

        # Hysteresis logic
        if self._state.is_speech:
            # Currently in speech — check if we should exit
            if db < self._silence_db:
                self._hangover_counter += 1
                if self._hangover_counter >= self._hangover_frames:
                    # Transition to silence
                    self._state.is_speech = False
                    self._state.in_utterance = False
                    self._hangover_counter = 0
                    self._state.silence_frames += 1
                    return False
                else:
                    # Still in hangover period — count as speech
                    self._state.speech_frames += 1
                    self._state.total_speech_frames += 1
                    return True
            else:
                # Still speech — reset hangover
                self._hangover_counter = 0
                self._state.speech_frames += 1
                self._state.total_speech_frames += 1
                return True
        else:
            # Currently in silence — check if we should enter speech
            if db >= self._speech_db:
                self._state.speech_frames += 1
                self._state.total_speech_frames += 1
                if self._state.speech_frames >= self._min_speech_frames:
                    # Transition to speech
                    self._state.is_speech = True
                    self._state.in_utterance = True
                    self._state.utterance_start_frame = (
                        self._state.frame_count - self._state.speech_frames
                    )
                    self._hangover_counter = 0
                    return True
                return True  # Potential speech start
            else:
                # Still silence
                self._state.speech_frames = 0
                self._state.silence_frames += 1
                self._state.total_silence_frames += 1
                return False

    @property
    def is_speech(self) -> bool:
        """Current speech state."""
        return self._state.is_speech

    @property
    def in_utterance(self) -> bool:
        """Whether we're in the middle of an utterance."""
        return self._state.in_utterance

    @property
    def speech_ratio(self) -> float:
        """Ratio of speech frames to total frames."""
        total = self._state.total_speech_frames + self._state.total_silence_frames
        if total == 0:
            return 0.0
        return self._state.total_speech_frames / total

    @property
    def state(self) -> VADState:
        return self._state


class BargeInDetector:
    """
    Detects barge-in (caller speaking while AI is speaking).

    Uses EnergyVAD to detect speech during TTS playback.
    Requires sustained speech for BARGE_IN_MIN_FRAMES to avoid
    false triggers from background noise.
    """

    BARGE_IN_MIN_FRAMES = int(os.getenv("BARGE_IN_MIN_FRAMES", "5"))  # ~100ms

    def __init__(self):
        self._vad = EnergyVAD()
        self._consecutive_speech = 0
        self._barge_in_detected = False

    def reset(self):
        """Reset barge-in detector state."""
        self._vad.reset()
        self._consecutive_speech = 0
        self._barge_in_detected = False

    def process_chunk(self, pcm_data: bytes) -> bool:
        """
        Check if barge-in is detected.

        Returns True if the caller has been speaking for
        BARGE_IN_MIN_FRAMES consecutive frames.
        """
        is_speech = self._vad.process_chunk(pcm_data)

        if is_speech:
            self._consecutive_speech += 1
            if self._consecutive_speech >= self.BARGE_IN_MIN_FRAMES:
                if not self._barge_in_detected:
                    logger.info("Barge-in detected after %d frames",
                                self._consecutive_speech)
                self._barge_in_detected = True
                return True
        else:
            self._consecutive_speech = max(0, self._consecutive_speech - 1)

        return False

    @property
    def barge_in_detected(self) -> bool:
        return self._barge_in_detected


class SilenceTimeoutDetector:
    """
    Detects prolonged silence from the caller.

    Used to handle cases where the caller stops responding:
    - After N seconds of silence, trigger a reprompt
    - After M seconds of silence, hang up gracefully
    """

    def __init__(
        self,
        reprompt_timeout_s: float = 5.0,
        hangup_timeout_s: float = 15.0,
    ):
        self._reprompt_timeout_s = reprompt_timeout_s
        self._hangup_timeout_s = hangup_timeout_s
        self._vad = EnergyVAD()
        self._silence_start: Optional[float] = None
        self._reprompt_sent = False

    def reset(self):
        """Reset silence timeout detector."""
        self._vad.reset()
        self._silence_start = None
        self._reprompt_sent = False

    def process_chunk(self, pcm_data: bytes, current_time: float) -> tuple[bool, bool]:
        """
        Process a chunk and return (should_reprompt, should_hangup).

        Args:
            pcm_data: PCM audio chunk
            current_time: Current timestamp (time.time())

        Returns:
            (should_reprompt, should_hangup) tuple
        """
        is_speech = self._vad.process_chunk(pcm_data)

        if is_speech:
            # Caller is speaking — reset silence timer
            self._silence_start = None
            self._reprompt_sent = False
            return False, False

        # Caller is silent
        if self._silence_start is None:
            self._silence_start = current_time

        silence_duration = current_time - self._silence_start

        # Check hangup timeout first (more important)
        if silence_duration >= self._hangup_timeout_s:
            return True, True

        # Check reprompt timeout
        if silence_duration >= self._reprompt_timeout_s and not self._reprompt_sent:
            self._reprompt_sent = True
            return True, False

        return False, False
