"""
Call Handler — orchestrates a single AI call session.

This is the central coordinator that ties together:
  - ESLClient (FreeSWITCH control)
  - YandexRealtimeClient (STT + LLM + TTS)
  - ScenarioEngine (ПОАП methodology, intent routing)
  - Humanizer (voice naturalness)
  - VAD / BargeIn detection

Flow:
  1. ESL originates call → CHANNEL_ANSWER event
  2. CallHandler activates → connects to Yandex Realtime
  3. Audio flows: FreeSWITCH → Yandex STT → LLM → TTS → FreeSWITCH
  4. Intent tags route through scenario engine
  5. On hangup → cleanup, save metrics, notify middleware

Constraints:
  - MAX_CONCURRENT_CALLS = 1
  - One CallHandler instance per call
  - TTFA target: 450ms
"""

import asyncio
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Callable, Awaitable

from .esl_client import esl_client, FIFO_DIR, PersistentFifoWriter
from .realtime_client import (
    YandexRealtimeClient, SessionConfig, IntentResult,
    create_realtime_client
)
from .audio_utils import (
    split_into_chunks, trim_leading_silence, add_pause_before,
    generate_silence, is_silence
)
from .vad import BargeInDetector, SilenceTimeoutDetector

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
MAX_CALL_DURATION_S = int(os.getenv("MAX_CALL_DURATION_S", "180"))  # 3 min
REPROMPT_TIMEOUT_S = float(os.getenv("REPROMPT_TIMEOUT_S", "5.0"))
HANGUP_SILENCE_S = float(os.getenv("HANGUP_SILENCE_S", "15.0"))
MAX_TURNS = int(os.getenv("MAX_TURNS", "20"))  # Max conversation turns
MAX_PUSH_ATTEMPTS = int(os.getenv("MAX_PUSH_ATTEMPTS", "1"))  # ПОАП: ONE push

# Scenario imports (lazy to avoid circular)
_scenario_engine = None


def _get_scenario_engine():
    global _scenario_engine
    if _scenario_engine is None:
        from scenarios.engine import ScenarioEngine
        _scenario_engine = ScenarioEngine()
    return _scenario_engine

# Humanizer (lazy)
_humanizer = None


def _get_humanizer():
    global _humanizer
    if _humanizer is None:
        from humanizer.humanizer import Humanizer
        _humanizer = Humanizer()
    return _humanizer


# ---------------------------------------------------------------------------
# Call states
# ---------------------------------------------------------------------------
class CallState(Enum):
    """States of a call session."""
    IDLE = "idle"
    RINGING = "ringing"
    CONNECTING_YANDEX = "connecting_yandex"
    ACTIVE = "active"
    AI_SPEAKING = "ai_speaking"
    CALLER_SPEAKING = "caller_speaking"
    REPROMPT = "reprompt"
    TRANSFERRING = "transferring"
    HANGING_UP = "hanging_up"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class CallMetrics:
    """Metrics collected during a call."""
    call_id: str = ""
    phone: str = ""
    scenario: str = ""
    state: CallState = CallState.IDLE
    started_at: float = 0.0
    answered_at: float = 0.0
    ended_at: float = 0.0
    duration_s: float = 0.0
    ttfa_ms: Optional[float] = None
    turns: int = 0
    intents: list[str] = field(default_factory=list)
    push_attempts: int = 0
    barge_ins: int = 0
    reprompts: int = 0
    hangup_cause: str = ""
    caller_speech_ratio: float = 0.0
    diagnostics: dict = field(default_factory=dict)
    outcome: str = ""  # "appointment", "callback", "refusal", "no_answer", "error"
    deal_id: Optional[int] = None
    recording_path: str = ""
    recording_error: str = ""


@dataclass
class CallConfig:
    """Configuration for a specific call."""
    phone: str = ""
    scenario: str = "cold_call"
    caller_id: Optional[str] = None
    deal_id: Optional[int] = None  # Local deal ID, resolved to Bitrix24 by repository
    contact_name: Optional[str] = None
    contact_data: Optional[dict] = None
    max_duration_s: int = MAX_CALL_DURATION_S
    max_turns: int = MAX_TURNS
    transfer_target: Optional[str] = None  # Live operator extension
    record: bool = True


class CallHandler:
    """
    Orchestrates a single AI call session.

    Lifecycle:
      1. created → 2. start() → 3. run() → 4. _cleanup()

    All I/O is async.  Uses asyncio.Lock for state transitions.
    """

    def __init__(self, config: CallConfig):
        self._config = config
        self._call_id = str(uuid.uuid4())
        self._state = CallState.IDLE
        self._metrics = CallMetrics(
            call_id=self._call_id,
            phone=config.phone,
            scenario=config.scenario,
            deal_id=config.deal_id,
        )
        self._durable_session = False
        self._remote_terminal = False
        self._session_uuid: Optional[str] = None  # FreeSWITCH UUID
        self._realtime: Optional[YandexRealtimeClient] = None
        self._fifo_path: Optional[str] = None
        self._fifo_writer: Optional[PersistentFifoWriter] = None
        self._cleanup_started = False
        self._recording_started = False
        self._recording_path = None
        self._barge_in = BargeInDetector()
        self._silence_detector = SilenceTimeoutDetector(
            reprompt_timeout_s=REPROMPT_TIMEOUT_S,
            hangup_timeout_s=HANGUP_SILENCE_S,
        )
        self._lock = asyncio.Lock()
        self._running = False
        self._tasks: list[asyncio.Task] = []

        # Callbacks
        self._on_complete: Optional[Callable[[CallMetrics], Awaitable[None]]] = None

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------
    @property
    def call_id(self) -> str:
        return self._call_id

    @property
    def state(self) -> CallState:
        return self._state

    @property
    def metrics(self) -> CallMetrics:
        return self._metrics

    @property
    def is_active(self) -> bool:
        return self._state not in (CallState.IDLE, CallState.COMPLETED, CallState.FAILED)

    # ------------------------------------------------------------------
    # Callbacks
    # ------------------------------------------------------------------
    def on_complete(self, handler: Callable[[CallMetrics], Awaitable[None]]):
        """Register callback for when call completes."""
        self._on_complete = handler

    # ------------------------------------------------------------------
    # State management
    # ------------------------------------------------------------------
    async def _set_state(self, new_state: CallState):
        async with self._lock:
            old_state = self._state
            self._state = new_state
            self._metrics.state = new_state
            logger.info("Call %s: %s → %s", self._call_id[:8], old_state.value, new_state.value)

    # ------------------------------------------------------------------
    # Call lifecycle
    # ------------------------------------------------------------------
    async def start(self, session_uuid: str):
        """
        Called when FreeSWITCH reports CHANNEL_ANSWER.
        session_uuid: FreeSWITCH session UUID.
        """
        if self._durable_session:
            from middleware import outbound_session
            if session_uuid != self.call_id or self._cleanup_started or self._remote_terminal:
                return
            if not outbound_session.transition(self.call_id, "answered"):
                return
        self._session_uuid = session_uuid
        self._metrics.answered_at = time.time()

        await self._set_state(CallState.CONNECTING_YANDEX)
        if self._remote_terminal or self._cleanup_started:
            return
        await self._run()

    async def _run(self):
        """Main call orchestration loop."""
        try:
            self._running = True
            self._metrics.started_at = time.time()

            # 1. Setup scenario
            engine = _get_scenario_engine()
            scenario = engine.load(self._config.scenario)
            system_prompt = engine.build_system_prompt(
                scenario,
                contact_name=self._config.contact_name,
                deal_id=self._config.deal_id,
                contact_data=self._config.contact_data,
            )

            # 2. Connect to Yandex Realtime
            self._realtime = create_realtime_client()
            self._register_realtime_callbacks()

            session_config = SessionConfig(
                system_prompt=('Первая реплика обязательно сообщает, что звонит автоматический помощник компании Про Климат. Не обещай цену, наличие, сроки или запись. ' + system_prompt),
            )

            connected = await asyncio.wait_for(self._realtime.connect(session_config), timeout=25.0)
            if self._remote_terminal or not self._running:
                return
            if not connected:
                logger.error("Failed to connect to Yandex Realtime for call %s",
                             self._call_id[:8])
                self._metrics.outcome = "technical_failure"
                await self._initiate_hangup("yandex_connection_failed")
                return

            await self._set_state(CallState.ACTIVE)

            # 3. Start recording (if enabled)
            if self._config.record:
                from core.esl_client import RECORD_DIR
                from pathlib import Path
                self._recording_path = str(Path(RECORD_DIR) / f"{self._session_uuid}.wav")
                try:
                    self._recording_started = await esl_client.start_record(self._session_uuid, self._recording_path)
                    if not self._recording_started:
                        raise RuntimeError("recording start not acknowledged")
                except asyncio.CancelledError:
                    self._recording_failed("recording_start_cancelled")
                    raise
                except Exception as exc:
                    from core.recording_validation import recording_failure_reason
                    self._recording_failed(recording_failure_reason(exc, "start"))
                    logger.exception("Recording start failed; conversation continues")

            # 4. Start audio relay tasks
            #    - Read from FIFO (caller audio) → Yandex
            #    - Yandex TTS audio → FIFO → FreeSWITCH
            #    These are handled by the realtime callbacks + event loop

            # 5. Wait for call to end (hangup, timeout, max turns, etc.)
            timeout_task = asyncio.create_task(self._timeout_watcher())
            self._tasks.append(timeout_task)

            # Wait until _running becomes False
            while self._running:
                if not esl_client.is_connected:
                    self._metrics.outcome = "technical_failure"
                    await self._initiate_hangup("esl_disconnected")
                    break
                if self._realtime is not None and not self._realtime.is_connected:
                    self._metrics.outcome = "technical_failure"
                    await self._initiate_hangup("websocket_disconnected")
                    break
                await asyncio.sleep(0.1)

        except asyncio.CancelledError:
            logger.info("Call %s cancelled", self._call_id[:8])
            if not self._remote_terminal:
                self._metrics.outcome = "technical_failure"
                self._metrics.hangup_cause = "call_cancelled"
        except Exception:
            logger.exception("Error in call %s", self._call_id[:8])
            self._metrics.outcome = "technical_failure"
            await self._initiate_hangup("internal_error")
        finally:
            await self._cleanup()

    # ------------------------------------------------------------------
    # Yandex Realtime callbacks
    # ------------------------------------------------------------------
    def _register_realtime_callbacks(self):
        """Register all Yandex Realtime event handlers."""
        rt = self._realtime

        rt.on_transcript(self._handle_transcript)
        rt.on_intent(self._handle_intent)
        rt.on_audio(self._handle_tts_audio)
        rt.on_error(self._handle_yandex_error)
        rt.on_eos(self._handle_end_of_speech)

    async def _handle_transcript(self, text: str, is_final: bool):
        """Handle STT transcript from Yandex."""
        if is_final:
            from core.conversation_context import clean_text
            text = clean_text(text)
            from core.sales_dialogue import STOP, normalized
            if self._durable_session and STOP.search(normalized(text)):
                from middleware.contact_consent import suppress
                suppress(self.call_id)
                self._metrics.outcome = 'do_not_contact_requested'
                await self._initiate_hangup('opt_out')
                return
            if self._state in (CallState.HANGING_UP, CallState.COMPLETED, CallState.FAILED):
                return
            logger.info("Call %s: Caller transcript received", self._call_id[:8])
            await self._set_state(CallState.CALLER_SPEAKING)
            self._metrics.turns += 1

            # Check max turns
            if self._metrics.turns >= self._config.max_turns:
                logger.info("Call %s: Max turns reached (%d)",
                            self._call_id[:8], self._metrics.turns)
                await self._initiate_hangup("max_turns_reached")

    async def _handle_intent(self, intent: IntentResult):
        """Handle parsed intent from LLM response."""
        if self._state in (CallState.HANGING_UP, CallState.COMPLETED, CallState.FAILED):
            return
        if getattr(intent, 'advisory_only', False):
            # Free-form model output cannot authorize transfer, suppression,
            # scheduling, or any other state mutation. Raw STT opt-out is separate.
            return
        logger.info("Call %s: Intent=%s", self._call_id[:8], intent.intent)

        self._metrics.intents.append(intent.intent)

        # Route through the configured scenario. Actions are enums, not strings.
        from scenarios.base import ScenarioAction
        engine = _get_scenario_engine()
        action = engine.evaluate(intent, self._metrics.turns, self._metrics.push_attempts,
                                 scenario_name=self._config.scenario)

        if action is ScenarioAction.HANGUP:
            if intent.intent in ("do_not_contact", "do_not_call"):
                if self._durable_session:
                    from middleware.contact_consent import suppress
                    suppress(self.call_id)
                self._metrics.outcome = "do_not_contact_requested"
            elif intent.intent in ("refusal", "not_interested", "cancel"):
                self._metrics.outcome = "refusal"
            elif intent.intent in ("callback", "call_later"):
                self._metrics.outcome = "callback_requested_unconfirmed"
            elif intent.intent in ("busy", "no_time"):
                self._metrics.outcome = "unavailable"
            elif self._metrics.turns >= engine.load(self._config.scenario).config.max_turns:
                self._metrics.outcome = "turn_limit"
            else:
                self._metrics.outcome = "needs_review"
            await self._initiate_hangup(f"intent:{intent.intent}")
            return

        if action is ScenarioAction.TRANSFER:
            await self._initiate_transfer()
            return

        if action is ScenarioAction.PUSH:
            if self._metrics.push_attempts < min(MAX_PUSH_ATTEMPTS, 1):
                self._metrics.push_attempts += 1
            else:
                await self._initiate_hangup("max_push_attempts")
            return

        if action is ScenarioAction.REPROMPT:
            await self._send_reprompt()
            return

        # No tool result or scheduling acknowledgement exists in this legacy
        # handler. Record only an unconfirmed request, never a booked meeting.
        if intent.intent in ("appointment", "book", "schedule", "agree", "confirm"):
            self._metrics.outcome = "appointment_requested_unconfirmed"
        elif intent.intent in ("callback", "call_later", "reschedule"):
            self._metrics.outcome = "callback_requested_unconfirmed"

    async def _handle_tts_audio(self, pcm_data: bytes):
        """
        Handle TTS audio from Yandex → stream to FreeSWITCH via FIFO.
        """
        if self._state in (CallState.HANGING_UP, CallState.COMPLETED, CallState.FAILED):
            return
        await self._set_state(CallState.AI_SPEAKING)

        # Humanize: add small variations (handled before TTS, but we can
        # add post-TTS micro-pauses here if needed)

        # Stream to FreeSWITCH FIFO
        if not self._fifo_path:
            raise RuntimeError("playback FIFO is not configured")
        if self._fifo_writer is None:
            self._fifo_writer = PersistentFifoWriter(self._fifo_path)
        await self._fifo_writer.write(pcm_data)

        # Record TTFA
        if self._metrics.ttfa_ms is None and self._realtime:
            self._metrics.ttfa_ms = self._realtime.state.ttfa_ms

    async def _handle_yandex_error(self, error_msg: str):
        """Handle Yandex API error."""
        if self._cleanup_started or self._state in (CallState.HANGING_UP, CallState.COMPLETED, CallState.FAILED):
            return
        reason = error_msg if error_msg in ("audio_playback_failed", "websocket_disconnected") else "yandex_error"
        logger.error("Call %s: realtime failure: %s", self._call_id[:8], reason)
        self._metrics.outcome = "technical_failure"
        await self._initiate_hangup(reason)

    async def _handle_end_of_speech(self):
        """Handle server VAD end-of-speech detection."""
        if self._state == CallState.AI_SPEAKING:
            await self._set_state(CallState.CALLER_SPEAKING)
        elif self._state == CallState.CALLER_SPEAKING:
            # Caller stopped speaking — waiting for AI response
            await self._set_state(CallState.ACTIVE)

    # ------------------------------------------------------------------
    # Barge-in handling
    # ------------------------------------------------------------------
    async def _check_barge_in(self, pcm_data: bytes):
        """Check for barge-in during AI speech."""
        if self._barge_in.process_chunk(pcm_data):
            self._metrics.barge_ins += 1
            logger.info("Call %s: Barge-in detected", self._call_id[:8])
            # Interrupt current TTS
            if self._realtime:
                await self._realtime.interrupt()

    # ------------------------------------------------------------------
    # Reprompt
    # ------------------------------------------------------------------
    async def _send_reprompt(self):
        """Send a reprompt when caller is silent."""
        self._metrics.reprompts += 1
        await self._set_state(CallState.REPROMPT)
        if self._realtime:
            await self._realtime.send_text(
                "[СИСТЕМА: Абонент молчит. Вежливо переспроси, повтори главный вопрос.]"
            )

    # ------------------------------------------------------------------
    # Transfer to live operator
    # ------------------------------------------------------------------
    async def _initiate_transfer(self):
        """Transfer call to a live operator."""
        if not self._config.transfer_target:
            logger.warning("Call %s: Transfer requested but no target configured",
                           self._call_id[:8])
            await self._initiate_hangup("no_transfer_target")
            return

        await self._set_state(CallState.TRANSFERRING)
        logger.info("Call %s: Transferring to %s",
                    self._call_id[:8], self._config.transfer_target)

        transferred = False
        if self._session_uuid:
            try:
                transferred = await esl_client.transfer(self._session_uuid, self._config.transfer_target)
            except Exception:
                logger.exception("Transfer command failed")
        if not transferred:
            self._metrics.outcome = "technical_failure"
            await self._initiate_hangup("transfer_failed")
            return
        self._metrics.outcome = "transfer"
        self._metrics.hangup_cause = "transferred"
        self._running = False

    # ------------------------------------------------------------------
    # Hangup
    # ------------------------------------------------------------------
    async def _initiate_hangup(self, cause: str = "normal"):
        """Initiate call hangup."""
        if self._state in (CallState.HANGING_UP, CallState.COMPLETED):
            return  # Already hanging up

        await self._set_state(CallState.HANGING_UP)
        self._metrics.hangup_cause = cause
        try:
            if self._session_uuid and not await esl_client.hangup(self._session_uuid):
                self._metrics.outcome = "technical_failure"
                logger.error("Call %s: hangup not acknowledged", self._call_id[:8])
        except Exception:
            self._metrics.outcome = "technical_failure"
            logger.exception("Hangup command failed")
        finally:
            self._running = False

    async def handle_hangup_event(self, cause: str = ""):
        """
        Called when FreeSWITCH sends CHANNEL_HANGUP event.
        This is the external trigger (caller hung up, etc.).
        """
        if self._remote_terminal:
            return
        if self._durable_session:
            from middleware import outbound_session
            if not outbound_session.transition(self.call_id, "terminal", cause):
                return
        logger.info("Call %s: Hangup event received: %s", self._call_id[:8], cause)
        self._remote_terminal = True
        if self._state not in (CallState.COMPLETED, CallState.FAILED):
            if not self._metrics.hangup_cause:
                self._metrics.hangup_cause = cause or "caller_hangup"
            if not self._metrics.outcome:
                self._metrics.outcome = "caller_hangup"
            self._running = False

    # ------------------------------------------------------------------
    # Timeout watcher
    # ------------------------------------------------------------------
    async def _timeout_watcher(self):
        """Watch for call duration timeout."""
        max_duration = self._config.max_duration_s
        await asyncio.sleep(max_duration)
        if self._running:
            logger.info("Call %s: Max duration reached (%ds)",
                        self._call_id[:8], max_duration)
            self._metrics.outcome = "timeout"
            await self._initiate_hangup("max_duration")

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------
    def _recording_failed(self, reason):
        self._metrics.recording_path = ""
        if not self._metrics.recording_error:
            self._metrics.recording_error = reason
        self._metrics.diagnostics["recording_error"] = self._metrics.recording_error

    async def _cleanup(self):
        """Clean up all resources for this call."""
        if self._cleanup_started:
            return
        self._cleanup_started = True
        self._running = False
        if self._durable_session:
            from middleware import outbound_session
            # Local teardown is not a remote terminal event. Terminal is sticky.
            outbound_session.transition(self.call_id, "unknown")
        # Cancel background tasks
        for task in self._tasks:
            if not task.done():
                task.cancel()
        for task in self._tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks.clear()

        # Disconnect playback before closing its sink.
        if self._realtime:
            try:
                await self._realtime.disconnect()
                if isinstance(self._realtime, YandexRealtimeClient):
                    self._metrics.diagnostics.update(self._realtime.metrics_summary())
                    self._metrics.ttfa_ms = self._realtime.state.ttfa_ms
            except Exception:
                logger.exception("Realtime cleanup failed")
            finally:
                self._realtime = None
        if self._fifo_writer:
            try:
                await self._fifo_writer.close()
            except Exception:
                logger.exception("FIFO writer cleanup failed")
            finally:
                self._fifo_writer = None

        # Stop recording
        if self._recording_started and self._session_uuid:
            self._recording_started = False  # consume the stop attempt before awaiting it
            try:
                if not await esl_client.stop_record(self._session_uuid):
                    raise RuntimeError("recording stop not acknowledged")
                from core.recording_validation import validate_private_recording
                duration = await asyncio.to_thread(validate_private_recording, self._recording_path)
                self._metrics.recording_path = self._recording_path
                self._metrics.diagnostics["recording_duration_s"] = duration
            except Exception as exc:
                from core.recording_validation import recording_failure_reason
                self._recording_failed(recording_failure_reason(exc, "stop"))
                logger.exception("Recording cleanup failed")

        # Clean up FIFO
        if self._fifo_path:
            await esl_client.remove_fifo(self._fifo_path)
            self._fifo_path = None

        # Calculate final metrics
        self._metrics.ended_at = time.time()
        if self._metrics.answered_at:
            self._metrics.duration_s = self._metrics.ended_at - self._metrics.answered_at

        if self._state == CallState.FAILED or self._metrics.outcome == "technical_failure":
            await self._set_state(CallState.FAILED)
        else:
            await self._set_state(CallState.COMPLETED)

        logger.info("Call diagnostics: %s", json.dumps({
            'call_id': self._call_id,
            'state': self._state.value,
            'metrics': self._metrics.diagnostics,
        }, ensure_ascii=False))

        # Notify callback
        if self._on_complete:
            try:
                await self._on_complete(self._metrics)
            except Exception:
                logger.exception("Error in on_complete callback")

        logger.info(
            "Call %s completed: duration=%.1fs, turns=%d, outcome=%s, ttfa=%s",
            self._call_id[:8],
            self._metrics.duration_s,
            self._metrics.turns,
            self._metrics.outcome,
            f"{self._metrics.ttfa_ms:.0f}ms" if self._metrics.ttfa_ms else "N/A",
        )

    # ------------------------------------------------------------------
    # Audio relay (called from ESL event loop)
    # ------------------------------------------------------------------
    async def feed_caller_audio(self, pcm_data: bytes):
        """
        Feed caller's PCM audio to Yandex Realtime for STT.

        Called by the ESL event loop when audio is received from FreeSWITCH.
        """
        if not self._running or self._cleanup_started or self._state in (CallState.HANGING_UP, CallState.TRANSFERRING):
            return
        if self._realtime and not self._realtime.is_connected:
            await self._handle_yandex_error("websocket_disconnected")
            return
        if self._realtime:
            # Check for barge-in if AI is speaking
            try:
                if self._state == CallState.AI_SPEAKING:
                    await self._check_barge_in(pcm_data)
                await self._realtime.send_audio(pcm_data)
            except ConnectionError:
                await self._handle_yandex_error("websocket_disconnected")
                return

            # Check silence timeout
            should_reprompt, should_hangup = self._silence_detector.process_chunk(
                pcm_data, time.time()
            )
            if should_hangup:
                if not self._metrics.outcome:
                    self._metrics.outcome = "silence_hangup"
                await self._initiate_hangup("silence_timeout")
            elif should_reprompt:
                try:
                    await self._send_reprompt()
                except ConnectionError:
                    await self._handle_yandex_error("websocket_disconnected")


# ---------------------------------------------------------------------------
# Active call registry (for 1-call limit, this is trivial)
# ---------------------------------------------------------------------------
_active_handler: Optional[CallHandler] = None


def get_active_handler() -> Optional[CallHandler]:
    """Get the currently active call handler (None if no call active)."""
    return _active_handler


def set_active_handler(handler: Optional[CallHandler]):
    """Set the currently active call handler."""
    global _active_handler
    _active_handler = handler
