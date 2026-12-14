"""
Yandex Realtime API Client — single WebSocket for STT + YandexGPT + TTS.

Protocol:
  - Single WebSocket connection to Yandex Realtime API
  - Model: speech-realtime-250923
  - Server VAD (Voice Activity Detection)
  - Audio: PCM 16-bit LE 8kHz mono
  - Intent-tagging: [INTENT:tag] prefix in LLM responses
  - Regex: ^[INTENT:(.*?)](.*)

Flow:
  1. Connect WS → send session config (voice, scenario, VAD params)
  2. Send PCM audio chunks from FreeSWITCH → Yandex (STT)
  3. Receive partial/final transcripts
  4. Receive LLM responses with [INTENT:tag] prefix
  5. Receive TTS PCM audio chunks → pipe to FreeSWITCH FIFO
"""

import asyncio
import json
import logging
import os
import re
import time
from typing import Optional, Callable, Awaitable
from dataclasses import dataclass, field

import aiohttp

from .audio_playback import AudioPlayback, PlaybackOverflow
from .latency_metrics import LatencySamples

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
YANDEX_REALTIME_URL = os.getenv(
    "YANDEX_REALTIME_URL",
    "wss://smartertalk.speechkit.yandex.net/ws/v1/public/speech/realtime"
)
YANDEX_API_KEY = os.getenv("YANDEX_API_KEY", "")
YANDEX_FOLDER_ID = os.getenv("YANDEX_FOLDER_ID", "")

# Intent-tagging regex
INTENT_REGEX = re.compile(r"^\[INTENT:(.*?)\](.*)", re.DOTALL)

# Default voice config
DEFAULT_VOICE = "jane"
DEFAULT_VOICE_EMOTION = ""  # Deprecated: Yandex Realtime API no longer supports emotion parameter
DEFAULT_MODEL = "speech-realtime-250923"

# VAD parameters (server-side)
VAD_SILENCE_THRESHOLD_MS = int(os.getenv("VAD_SILENCE_THRESHOLD_MS", "700"))
VAD_SPEECH_THRESHOLD_MS = int(os.getenv("VAD_SPEECH_THRESHOLD_MS", "100"))
VAD_EOS_DELAY_MS = int(os.getenv("VAD_EOS_DELAY_MS", "500"))

# TTFA budget
TTFA_TARGET_MS = int(os.getenv("TTFA_TARGET_MS", "450"))

# Reconnect
MAX_RECONNECT_ATTEMPTS = 5
RECONNECT_DELAY_S = 2.0


@dataclass
class IntentResult:
    """Parsed intent from LLM response."""
    intent: str
    text: str
    advisory_only: bool = False


@dataclass
class SessionConfig:
    """Yandex Realtime session configuration."""
    voice: str = DEFAULT_VOICE
    emotion: str = DEFAULT_VOICE_EMOTION
    model: str = DEFAULT_MODEL
    system_prompt: str = ""
    temperature: float = 0.4
    max_tokens: int = 150
    vad_silence_threshold_ms: int = VAD_SILENCE_THRESHOLD_MS
    vad_speech_threshold_ms: int = VAD_SPEECH_THRESHOLD_MS
    vad_eos_delay_ms: int = VAD_EOS_DELAY_MS


@dataclass
class RealtimeState:
    """Mutable state for a Realtime session."""
    session_id: str = ""
    is_connected: bool = False
    is_speaking: bool = False
    last_intent: Optional[IntentResult] = None
    transcript_buffer: str = ""
    response_buffer: str = ""
    audio_chunks_sent: int = 0
    audio_chunks_received: int = 0
    started_at: float = 0.0
    ttfa_ms: Optional[float] = None  # Time To First Audio
    first_audio_sent_at: Optional[float] = None
    first_response_at: Optional[float] = None
    first_text_ms: Optional[float] = None
    session_started_monotonic: Optional[float] = None
    speech_end_monotonic: Optional[float] = None
    turn_audio_ms: list[float] = field(default_factory=list)


class YandexRealtimeClient:
    """
    WebSocket client for Yandex Realtime API.

    Handles:
      - Connection lifecycle with auto-reconnect
      - PCM audio streaming (inbound from caller → STT)
      - Transcript processing (STT output)
      - LLM response parsing (intent-tagging)
      - TTS audio streaming (outbound to caller via FIFO)
    """

    def __init__(self):
        self._ws: Optional[aiohttp.ClientWebSocketResponse] = None
        self._session: Optional[aiohttp.ClientSession] = None
        self._state = RealtimeState()
        self._config = SessionConfig()
        self._recv_task: Optional[asyncio.Task] = None
        self._running = False
        self._playback: Optional[AudioPlayback] = None
        self._last_playback_metrics = None
        self._turn_latency = LatencySamples(256)

        # Callbacks
        self._on_transcript: Optional[Callable[[str, bool], Awaitable[None]]] = None
        self._on_intent: Optional[Callable[[IntentResult], Awaitable[None]]] = None
        self._on_audio: Optional[Callable[[bytes], Awaitable[None]]] = None
        self._on_error: Optional[Callable[[str], Awaitable[None]]] = None
        self._on_eos: Optional[Callable[[], Awaitable[None]]] = None  # End of speech

    # ------------------------------------------------------------------
    # Callback registration
    # ------------------------------------------------------------------
    def on_transcript(self, handler: Callable[[str, bool], Awaitable[None]]):
        """Register handler for STT transcripts: (text, is_final)."""
        self._on_transcript = handler

    def on_intent(self, handler: Callable[[IntentResult], Awaitable[None]]):
        """Register handler for parsed intents from LLM responses."""
        self._on_intent = handler

    def on_audio(self, handler: Callable[[bytes], Awaitable[None]]):
        """Register handler for TTS audio chunks (PCM 16-bit LE 8kHz)."""
        self._on_audio = handler

    def on_error(self, handler: Callable[[str], Awaitable[None]]):
        """Register handler for errors."""
        self._on_error = handler

    def on_eos(self, handler: Callable[[], Awaitable[None]]):
        """Register handler for end-of-speech detection."""
        self._on_eos = handler

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------
    async def connect(self, config: Optional[SessionConfig] = None) -> bool:
        """
        Open WebSocket connection to Yandex Realtime API.

        Sends session configuration upon successful connection.
        """
        if config:
            self._config = config

        from .secret_config import require_secret
        try:
            require_secret("YANDEX_API_KEY", YANDEX_API_KEY)
        except RuntimeError as exc:
            logger.error("%s", exc)
            return False

        self._session = aiohttp.ClientSession()
        headers = {
            "Authorization": f"Api-Key {YANDEX_API_KEY}",
        }

        try:
            self._ws = await asyncio.wait_for(self._session.ws_connect(
                YANDEX_REALTIME_URL,
                headers=headers,
                heartbeat=15,
                receive_timeout=30,
            ), timeout=10.0)
            self._state.is_connected = True
            self._state.started_at = time.time()
            self._state.session_started_monotonic = time.monotonic()
            logger.info("Connected to Yandex Realtime API")

            # Send session configuration
            await asyncio.wait_for(self._send_config(), timeout=10.0)
            if not self._state.is_connected:
                raise ConnectionError("session configuration failed")

            # Playback has its own worker, independent of the network reader.
            if self._on_audio:
                self._playback = AudioPlayback(self._on_audio)
                self._playback.start()
                self._playback.task.add_done_callback(self._playback_finished)
            # Start receive loop
            self._running = True
            self._recv_task = asyncio.create_task(self._recv_loop())

            return True

        except asyncio.CancelledError:
            await self.disconnect()
            raise
        except Exception as e:
            status = getattr(e, "status", None)
            category = {401: "authentication", 402: "payment_required",
                        403: "access_denied", 429: "rate_or_quota"}.get(status, "connection_failure")
            logger.warning("Realtime connection failed: category=%s status=%s", category, status)
            await self.disconnect()
            return False

    def _playback_finished(self, task: asyncio.Task):
        # A local sink failure must wake the network reader even if no more
        # provider frames arrive. Do not reconnect to the cloud for this.
        player = self._playback
        if self._running and player is not None and player.task is task and player.failed:
            self._state.is_connected = False
            logger.error("Playback worker failed")
            if self._recv_task is not None:
                self._recv_task.cancel()

    async def disconnect(self):
        """Gracefully close WebSocket connection."""
        self._running = False
        if self._recv_task:
            task = self._recv_task
            self._recv_task = None
            if task is not asyncio.current_task():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        if self._playback is not None:
            await self._playback.close()
            logger.info("Playback summary: peak_bytes=%d max_wait_ms=%.1f delivered_bytes=%d overflows=%d failed=%s",
                        self._playback.peak_bytes, self._playback.max_wait_ms,
                        self._playback.delivered_bytes, self._playback.overflows, self._playback.failed)
            self._last_playback_metrics = self._playback.metrics_summary()
            self._playback = None
        if self._ws and not self._ws.closed:
            await self._ws.close()
        if self._session and not self._session.closed:
            await self._session.close()

        self._state.is_connected = False
        logger.info("Disconnected from Yandex Realtime API")

    def metrics_summary(self):
        return {
            "first_provider_text_ms": self._state.first_text_ms,
            "first_provider_audio_ms": self._state.ttfa_ms,
            "speech_end_to_next_provider_audio": self._turn_latency.summary(),
            "provider_audio_chunks": self._state.audio_chunks_received,
            "playback": (self._playback.metrics_summary()
                         if self._playback is not None else self._last_playback_metrics),
        }

    async def reconnect(self) -> bool:
        """A lost conversational session cannot be reconstructed by reconnecting."""
        logger.error("Realtime session reconnect refused; terminate and reconcile call")
        return False

    # ------------------------------------------------------------------
    # Send messages
    # ------------------------------------------------------------------
    async def _send_config(self):
        """Send session configuration to Yandex."""
        config_msg = {
            "type": "session.config",
            "data": {
                "model": self._config.model,
                "voice": self._config.voice,
                "system_prompt": self._config.system_prompt,
                "temperature": self._config.temperature,
                "max_tokens": self._config.max_tokens,
                "vad": {
                    "silence_threshold_ms": self._config.vad_silence_threshold_ms,
                    "speech_threshold_ms": self._config.vad_speech_threshold_ms,
                    "eos_delay_ms": self._config.vad_eos_delay_ms,
                },
                "audio_format": {
                    "encoding": "PCM_S16LE",
                    "sample_rate": 8000,
                },
            },
        }
        await self._send_json(config_msg)
        logger.info("Session config sent: voice=%s, model=%s",
                     self._config.voice, self._config.model)

    async def send_audio(self, pcm_data: bytes):
        """
        Send PCM audio chunk to Yandex for STT processing.

        Audio must be: PCM 16-bit LE, 8000 Hz, mono.
        """
        if not self._state.is_connected or not self._ws or self._ws.closed:
            raise ConnectionError("audio transport unavailable")

        try:
            await asyncio.wait_for(self._ws.send_bytes(pcm_data), timeout=2.0)
            self._state.audio_chunks_sent += 1
        except Exception as e:
            logger.error("Audio send failed: %s", type(e).__name__)
            self._state.is_connected = False
            raise ConnectionError("audio send failed") from e

    async def send_text(self, text: str):
        """Send text message to Yandex (for injecting context / scenario updates)."""
        msg = {
            "type": "text_input",
            "data": {"text": text},
        }
        await self._send_json(msg)

    async def interrupt(self):
        """Signal interruption — stop current TTS generation."""
        msg = {"type": "interrupt"}
        if self._playback is not None:
            await self._playback.interrupt()
        await self._send_json(msg)
        self._state.is_speaking = False
        logger.debug("Sent interrupt signal")

    async def _send_json(self, data: dict):
        """Send JSON message via WebSocket."""
        if not self._ws or self._ws.closed:
            self._state.is_connected = False
            raise ConnectionError("websocket not connected")
        try:
            logger.debug("WS send type=%s", data.get("type", "unknown"))
            await self._ws.send_json(data)
        except Exception as e:
            logger.error("WebSocket JSON send failed: %s", type(e).__name__)
            self._state.is_connected = False
            raise ConnectionError("websocket send failed") from e

    # ------------------------------------------------------------------
    # Receive loop
    # ------------------------------------------------------------------
    async def _recv_loop(self):
        """Background task: receive and process WS messages."""
        ws = self._ws
        while self._running and ws is not None and self._ws is ws and not ws.closed:
            try:
                msg = await ws.receive()

                if msg.type == aiohttp.WSMsgType.TEXT:
                    await self._handle_text_message(msg.data)

                elif msg.type == aiohttp.WSMsgType.BINARY:
                    await self._handle_binary_message(msg.data)

                elif msg.type == aiohttp.WSMsgType.ERROR:
                    logger.error("WebSocket transport error")
                    break

                elif msg.type in (aiohttp.WSMsgType.CLOSED,
                                  aiohttp.WSMsgType.CLOSING,
                                  aiohttp.WSMsgType.CLOSE):
                    logger.info("WS closed by server")
                    break

            except (PlaybackOverflow, ValueError):
                logger.error("Audio playback rejected a frame; terminating realtime session")
                self._state.is_connected = False
                if self._playback is not None:
                    await self._playback.close()
                if self._on_error:
                    await self._on_error("audio_playback_failed")
                return
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("WebSocket receive failed: %s", type(e).__name__)
                break

        if self._ws is ws:
            self._state.is_connected = False
            if self._running and self._on_error:
                reason = ("audio_playback_failed" if self._playback is not None and self._playback.failed
                          else "websocket_disconnected")
                await self._on_error(reason)
        logger.info("Recv loop exited")

    async def _handle_text_message(self, raw: str):
        """Parse and dispatch a text message from Yandex."""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("Non-JSON text message: %s", raw[:200])
            return

        msg_type = data.get("type", "")

        if msg_type == "session.created":
            self._state.session_id = data.get("data", {}).get("session_id", "")
            logger.info("Session created: %s", self._state.session_id)

        elif msg_type == "transcript.partial":
            text = data.get("data", {}).get("text", "")
            from .conversation_context import clean_text
            text = clean_text(text)[:4000]
            self._state.transcript_buffer = text
            if self._on_transcript:
                await self._on_transcript(text, is_final=False)

        elif msg_type == "transcript.final":
            from .conversation_context import clean_text
            text = clean_text(data.get("data", {}).get("text", ""))[:4000]
            self._state.transcript_buffer = text
            if self._on_transcript:
                await self._on_transcript(text, is_final=True)

        elif msg_type == "response.text":
            text = data.get("data", {}).get("text", "")
            self._state.response_buffer = text

            # Parse intent tag
            intent_result = self._parse_intent(text[:4000])
            # Provider text is advisory, never authorization for a privileged action.
            intent_result.advisory_only = True
            self._state.last_intent = intent_result

            if self._state.first_response_at is None:
                self._state.first_response_at = time.time()
                if self._state.session_started_monotonic is not None:
                    self._state.first_text_ms = (
                        time.monotonic() - self._state.session_started_monotonic
                    ) * 1000
                    logger.info("First provider text: %.0f ms", self._state.first_text_ms)

            if self._on_intent:
                await self._on_intent(intent_result)

        elif msg_type == "response.end":
            self._state.is_speaking = False
            logger.debug("Response generation ended")

        elif msg_type == "speech.end":
            """Server VAD detected end of speech."""
            self._state.speech_end_monotonic = time.monotonic()
            if self._on_eos:
                await self._on_eos()

        elif msg_type == "error":
            error_msg = data.get("data", {}).get("message", "Unknown error")
            logger.error("Yandex API error: %s", error_msg)
            if self._on_error:
                await self._on_error(error_msg)

        else:
            logger.debug("Unhandled message type: %s", msg_type)

    async def _handle_binary_message(self, data: bytes):
        """
        Handle binary message — TTS audio output from Yandex.

        Format: PCM 16-bit LE 8kHz mono
        """
        if not data:
            return
        if not isinstance(data, bytes) or len(data) % 2:
            raise ValueError("invalid PCM16")
        now = time.monotonic()
        if self._state.first_audio_sent_at is None:
            self._state.first_audio_sent_at = time.time()
            if self._state.session_started_monotonic is not None:
                self._state.ttfa_ms = (now - self._state.session_started_monotonic) * 1000
                logger.info("First provider audio: %.0f ms", self._state.ttfa_ms)
        if self._state.speech_end_monotonic is not None:
            latency = (now - self._state.speech_end_monotonic) * 1000
            self._state.speech_end_monotonic = None
            self._turn_latency.add(latency)
            self._state.turn_audio_ms.append(latency)
            if len(self._state.turn_audio_ms) > 256:
                self._state.turn_audio_ms.pop(0)
            logger.info("Provider speech-end to next audio: %.0f ms", latency)
        self._state.is_speaking = True

        self._state.audio_chunks_received += 1

        if self._playback is not None:
            self._playback.submit(data)
        elif self._on_audio:
            # Explicit direct invocation remains available for offline callers.
            await self._on_audio(data)

    # ------------------------------------------------------------------
    # Intent parsing
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_intent(text: str) -> IntentResult:
        """
        Parse [INTENT:tag] prefix from LLM response.

        Regex: ^[INTENT:(.*?)](.*)
        Falls back to intent="unknown" if no tag found.
        """
        from .conversation_context import clean_text
        match = INTENT_REGEX.match(text.strip())
        if match:
            return IntentResult(
                intent=match.group(1).strip(),
                text=clean_text(match.group(2)),
            )
        return IntentResult(intent="unknown", text=clean_text(text))

    # ------------------------------------------------------------------
    # State access
    # ------------------------------------------------------------------
    @property
    def state(self) -> RealtimeState:
        return self._state

    @property
    def is_connected(self) -> bool:
        return self._state.is_connected

    @property
    def is_speaking(self) -> bool:
        return self._state.is_speaking

    @property
    def last_intent(self) -> Optional[IntentResult]:
        return self._state.last_intent


# ---------------------------------------------------------------------------
# Singleton factory
# ---------------------------------------------------------------------------
def create_realtime_client() -> YandexRealtimeClient:
    """Create a new YandexRealtimeClient instance per call session."""
    return YandexRealtimeClient()
