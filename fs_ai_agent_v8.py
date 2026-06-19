#!/usr/bin/env python3
"""
FreeSWITCH AI Sales Agent v8 — Yandex Realtime API + Scenario Engine + Humanizer
=================================================================================
Single WebSocket pipeline: STT + YandexGPT + TTS + Server VAD

Changes from v7:
  - FIXED: Echo feedback loop (input_audio_buffer.clear, echo rejection, longer silence)
  - ADDED: Scenario engine integration (ПОАП methodology, intent-driven actions)
  - ADDED: Humanizer integration (natural speech patterns)
  - ADDED: Intent parsing from LLM responses ([INTENT:xxx] tags)
  - FIXED: Better farewell detection via intent evaluation
  - ADDED: Clear conversation turn logging

v8.1 HOTFIX — Intent tag leaking to TTS (CRITICAL):
  - BUG: Realtime API session used output_modalities=["audio"], so Yandex
    synthesized speech DIRECTLY from the raw LLM output that still contained the
    [INTENT:xxx] tag. The tag was spoken aloud ("open bracket INTENT greeting...").
    The intent was parsed/stripped on a separate text variable that was never used
    for audio synthesis — the played audio came from realtime.audio_buffer which
    already had the tag baked in.
  - FIX: Switched output_modalities to ["text"]. The LLM text is received via
    response.output_text.delta, the [INTENT:xxx] tag is parsed + stripped, the
    clean humanized text is then synthesized to 8kHz speech via Yandex SpeechKit
    TTS and played. The Realtime API audio buffer (which held the spoken tag) is
    no longer used for playback. Defense-in-depth: [INTENT:...] / [pause:..]
    markers are stripped again immediately before TTS so they can never be spoken.

Architecture:
  Caller → SIP → FreeSWITCH → ESL → v8 agent
                                     ↕ WebSocket
                              Yandex Realtime API
                           (STT + YandexGPT + TTS)
                                     ↕
                              Audio PCM 8kHz
                                     ↓
                          FreeSWITCH → uuid_broadcast
"""

import asyncio, json, os, sys, signal, logging, time, wave, struct, socket, re, base64, io
from pathlib import Path
from dotenv import load_dotenv
import aiohttp

# v8: Add scenario engine and humanizer to path
sys.path.insert(0, '/opt/ai-caller')
from scenarios.engine import ScenarioEngine
from scenarios.base import Scenario, ScenarioConfig, ScenarioAction, ObjectionHandler
from scenarios.poap import POAPScenario
from humanizer.humanizer import Humanizer
from humanizer.presets import HumanizerConfig

load_dotenv("/opt/ai-caller/.env")

# --- Config ---
ESL_HOST = "127.0.0.1"
ESL_PORT = 8021
ESL_PASSWORD = "ClueCon"

# Yandex Realtime API credentials (WebSocket: STT + YandexGPT). Uses the REALTIME key/folder.
YANDEX_API_KEY = os.getenv("YC_REALTIME_API_KEY", os.getenv("YC_API_KEY", ""))
YANDEX_FOLDER_ID = os.getenv("YC_REALTIME_FOLDER_ID", os.getenv("YC_FOLDER_ID", ""))

# v8.1: Yandex SpeechKit TTS uses a SEPARATE key+folder from the Realtime API.
# The Realtime key/folder (YC_REALTIME_*) are bound to the realtime folder and return
# HTTP 401 ("folder ID does not match") on the SpeechKit TTS endpoint. SpeechKit TTS
# MUST use YC_API_KEY + YC_FOLDER_ID. Verified working 200 OK with these credentials.
SPEECHKIT_TTS_API_KEY = os.getenv("YC_API_KEY", os.getenv("YANDEX_API_KEY", ""))
SPEECHKIT_TTS_FOLDER_ID = os.getenv("YC_FOLDER_ID", os.getenv("YANDEX_FOLDER_ID", ""))

# Realtime API settings
REALTIME_MODEL = "speech-realtime-250923"
REALTIME_VOICE = "jane"
REALTIME_ROLE = ""  # Deprecated: Yandex Realtime API no longer supports role/emotion parameter
REALTIME_RATE = 8000  # 8kHz for telephony
REALTIME_VAD_THRESHOLD = 0.5   # v8.2: More sensitive for faster response
REALTIME_VAD_SILENCE_MS = 700  # v8.2: Reduced from 1200ms to 700ms for faster response

# SIP settings
SIP_PROFILE = "telphin"
CALLER_ID = "74212929876"
TARGET_PHONE = os.getenv("TARGET_PHONE", "+79141539616")

# Directories
SOUNDS_DIR = Path("/opt/freeswitch/sounds/custom")
RECORDINGS_DIR = Path("/opt/freeswitch/recordings")
# v8.3: RAM-backed tmpfs for in-memory WAV playback (eliminates disk I/O, -10-30ms)
RAMDISK_DIR = Path("/dev/shm/ai-tts")

# Call settings
MAX_CALL_DURATION = 120  # seconds
MAX_SILENCE_TURNS = 3    # consecutive no-speech turns before ending

# Fallback system prompt (used when scenario engine is unavailable)
SYSTEM_PROMPT = """Ты — Евгения (можно Женя), девушка-менеджер из компании "Про Климат". Звонишь клиентам предложить климатическое оборудование.

ЖЁСТКИЕ ПРАВИЛА:
- Говори НЕ БОЛЕЕ 8-12 слов за раз! Это телефон, длинные фразы невыносимы
- Одно-два коротких предложения максимум
- Никаких длинных вступлений и пояснений
- Будь тёплой и приветливой, но КРАТКО
- Ты женщина, говори от женского лица
- Не используй эмодзи и скобочки
- Если клиент не заинтересован — тепло попрощайся
- Если заинтересован — спроси про замер
- Отвечай только текстом для произнесения вслух
- Никогда не называйся Алисой или Джейн — твоё имя Евгения, можно Женя
- ВСЕГДА начинай ответ с тега намерения: [INTENT:название]"""

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[
        logging.FileHandler('/var/log/fs-ai-agent.log', mode='a'),
        logging.StreamHandler()
    ]
)
log = logging.getLogger(__name__)

SOUNDS_DIR.mkdir(parents=True, exist_ok=True)
RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
RAMDISK_DIR.mkdir(parents=True, exist_ok=True)  # v8.3: /dev/shm/ai-tts


# ============================================================
# ESL Client (same as v6/v7, proven reliable)
# ============================================================
class ESLClient:
    def __init__(self, host, port, password):
        self.host = host
        self.port = port
        self.password = password
        self.sock = None
        self._buf = b""
        self._lock = asyncio.Lock()

    async def connect(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.connect((self.host, self.port))
        self.sock.settimeout(10)
        resp = self._read_headers()
        if "auth/request" not in resp.get("Content-Type", ""):
            raise Exception(f"No auth request: {resp}")
        self._send(f"auth {self.password}\n\n")
        resp = self._read_headers()
        if "+OK" not in resp.get("Reply-Text", ""):
            raise Exception(f"Auth failed: {resp}")
        log.info("[ESL] Connected and authenticated")

    def _send(self, data):
        self.sock.sendall(data.encode())

    def _read_headers(self):
        while b"\n\n" not in self._buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("ESL connection closed")
            self._buf += chunk
        header_data, _, self._buf = self._buf.partition(b"\n\n")
        headers = {}
        for line in header_data.decode('utf-8', errors='replace').split("\n"):
            if ": " in line:
                key, val = line.split(": ", 1)
                headers[key.strip()] = val.strip()
        return headers

    def _read_event(self, headers):
        content_length = int(headers.get("Content-Length", 0))
        while len(self._buf) < content_length:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("ESL connection closed")
            self._buf += chunk
        body = self._buf[:content_length].decode('utf-8', errors='replace')
        self._buf = self._buf[content_length:]
        event = dict(headers)
        for line in body.split("\n"):
            if ": " in line:
                key, val = line.split(": ", 1)
                event[key.strip()] = val.strip()
        return event

    async def api(self, cmd):
        async with self._lock:
            self._send(f"api {cmd}\n\n")
            headers = self._read_headers()
            if "Content-Length" in headers:
                body_len = int(headers["Content-Length"])
                while len(self._buf) < body_len:
                    chunk = self.sock.recv(4096)
                    if not chunk:
                        break
                    self._buf += chunk
                result = self._buf[:body_len].decode('utf-8', errors='replace')
                self._buf = self._buf[body_len:]
                return result.strip()
            return headers.get("Reply-Text", "")

    async def subscribe_events(self):
        async with self._lock:
            self._send("event plain CHANNEL_ANSWER CHANNEL_HANGUP CHANNEL_DESTROY CHANNEL_CREATE\n\n")
            headers = self._read_headers()
            log.info(f"[ESL] Subscribed to events")

    async def read_event(self, timeout=1.0):
        try:
            self.sock.settimeout(timeout)
            headers = self._read_headers()
            if "Content-Length" in headers:
                return self._read_event(headers)
            return headers
        except socket.timeout:
            return None
        except ConnectionError:
            return None

    def close(self):
        if self.sock:
            self.sock.close()
            self.sock = None


# ============================================================
# Yandex Realtime API Client (v8: with input_audio_buffer.clear)
# ============================================================
class RealtimeClient:
    """WebSocket client for Yandex Realtime API (STT + YandexGPT + TTS in one pipeline)."""

    def __init__(self, folder_id, api_key):
        self.folder_id = folder_id
        self.api_key = api_key
        self.ws = None
        self.session = None
        self.connected = False
        self.session_id = None

        # Audio output buffer — accumulates PCM chunks from server
        self.audio_buffer = bytearray()
        self.audio_event = asyncio.Event()

        # Recognized text from user
        self.user_transcripts = []
        self.transcript_event = asyncio.Event()

        # Response state
        self.response_active = False
        self.response_done_event = asyncio.Event()
        self.current_response_text = ""

        # Barge-in flag
        self.barge_in = False

        # Track user speech for echo detection
        self.user_speech_detected = False  # Set when server VAD detects real user speech

        # Error tracking
        self.last_error = None

        # Receive task
        self._recv_task = None

    async def connect(self):
        """Establish WebSocket connection to Yandex Realtime API."""
        wss_url = (
            f"wss://ai.api.cloud.yandex.net/v1/realtime"
            f"?model=gpt://{self.folder_id}/{REALTIME_MODEL}"
        )
        headers = {"Authorization": f"Api-Key {self.api_key}"}

        self.session = aiohttp.ClientSession()
        try:
            self.ws = await self.session.ws_connect(
                wss_url, headers=headers, heartbeat=20.0
            )
            self.connected = True
            log.info("[Realtime] WebSocket connected")

            # Start receiving messages
            self._recv_task = asyncio.create_task(self._receive_loop())

        except Exception as e:
            log.error(f"[Realtime] Connection failed: {e}")
            self.connected = False
            raise

    async def setup_session(self, system_prompt=None):
        """Configure the Realtime API session with our persona and audio settings.
        v8: Accepts system_prompt parameter from scenario engine."""
        if not self.ws or self.ws.closed:
            raise Exception("WebSocket not connected")

        prompt = system_prompt or SYSTEM_PROMPT

        # v8.1 FIX: output_modalities = ["text"] only. With ["audio"] the Realtime
        # API synthesized speech directly from the raw LLM output (which contains the
        # [INTENT:xxx] tag), so the tag was spoken aloud. Now we receive the text,
        # strip the tag, and synthesize clean speech ourselves via Yandex SpeechKit TTS.
        # The audio.output block is intentionally omitted — no longer needed for text output.
        await self.ws.send_json({
            "type": "session.update",
            "session": {
                "instructions": prompt,
                "output_modalities": ["text"],
                "audio": {
                    "input": {
                        "format": {"type": "audio/pcm", "rate": REALTIME_RATE},
                        "turn_detection": {
                            "type": "server_vad",
                            "threshold": REALTIME_VAD_THRESHOLD,
                            "silence_duration_ms": REALTIME_VAD_SILENCE_MS,
                        }
                    }
                }
            }
        })
        log.info(f"[Realtime] Session configured (text-only output, VAD silence={REALTIME_VAD_SILENCE_MS}ms, prompt={len(prompt)} chars)")

    async def send_audio(self, pcm_bytes):
        """Send a chunk of PCM audio (16-bit LE, 8kHz mono) to the server."""
        if not self.ws or self.ws.closed:
            return
        try:
            await self.ws.send_json({
                "type": "input_audio_buffer.append",
                "audio": base64.b64encode(pcm_bytes).decode("ascii")
            })
        except aiohttp.ClientConnectionResetError:
            log.warning("[Realtime] Connection reset while sending audio")
        except Exception as e:
            log.error(f"[Realtime] Send audio error: {e}")

    async def clear_input_buffer(self):
        """v8: Clear Yandex input audio buffer to remove echo audio that accumulated during playback."""
        try:
            if self.ws and not self.ws.closed:
                clear_msg = {"type": "input_audio_buffer.clear"}
                await self.ws.send(json.dumps(clear_msg))
                log.info("[Realtime] Cleared input audio buffer after playback")
        except Exception as e:
            log.warning(f"[Realtime] Failed to clear input buffer: {e}")

    async def request_response(self):
        """Request the model to generate a response."""
        if not self.ws or self.ws.closed:
            return
        try:
            await self.ws.send_json({"type": "response.create"})
        except Exception as e:
            log.error(f"[Realtime] Request response error: {e}")

    async def _receive_loop(self):
        """Background task that receives and processes WebSocket messages."""
        try:
            async for msg in self.ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        await self._handle_event(data)
                    except json.JSONDecodeError:
                        log.warning(f"[Realtime] Invalid JSON: {msg.data[:200]}")
                elif msg.type == aiohttp.WSMsgType.ERROR:
                    log.error(f"[Realtime] WS error: {self.ws.exception()}")
                    break
                elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
                    log.info("[Realtime] WebSocket closed")
                    break
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.error(f"[Realtime] Receive loop error: {e}")
        finally:
            self.connected = False
            self.audio_event.set()  # Wake up any waiting coroutines
            self.response_done_event.set()

    async def _handle_event(self, data):
        """Handle a single Realtime API event."""
        event_type = data.get("type", "")

        if event_type == "session.created":
            self.session_id = (data.get("session") or {}).get("id")
            log.info(f"[Realtime] Session created: {self.session_id}")

        elif event_type == "session.updated":
            log.info("[Realtime] Session updated")

        elif event_type == "conversation.item.input_audio_transcription.completed":
            transcript = data.get("transcript", "")
            if transcript:
                self.user_transcripts.append(transcript)
                self.transcript_event.set()
                log.info(f"[Realtime] User said: '{transcript}'")

        elif event_type == "input_audio_buffer.speech_started":
            # User started speaking — barge-in
            self.barge_in = True
            self.user_speech_detected = True
            log.info("[Realtime] Barge-in: user started speaking")

        elif event_type == "input_audio_buffer.speech_stopped":
            log.info("[Realtime] User stopped speaking")

        elif event_type == "response.created":
            self.response_active = True
            self.current_response_text = ""
            self.audio_buffer.clear()
            self.audio_event.clear()
            self.response_done_event.clear()
            log.info("[Realtime] Response creation started")

        elif event_type == "response.output_text.delta":
            delta = data.get("delta", "")
            if delta:
                self.current_response_text += delta
                log.debug(f"[Realtime] Text delta: '{delta}'")

        elif event_type == "response.output_audio.delta":
            delta = data.get("delta", "")
            if delta:
                try:
                    pcm_chunk = base64.b64decode(delta)
                    self.audio_buffer.extend(pcm_chunk)
                    self.audio_event.set()  # Signal that new audio is available
                except Exception as e:
                    log.error(f"[Realtime] Audio decode error: {e}")

        elif event_type == "response.output_audio.done":
            log.info(f"[Realtime] Audio output done, total {len(self.audio_buffer)} bytes")

        elif event_type == "response.done":
            self.response_active = False
            self.response_done_event.set()
            log.info(f"[Realtime] Response done, text: '{self.current_response_text}'")

        elif event_type == "error":
            self.last_error = data
            log.error(f"[Realtime] Server error: {json.dumps(data, ensure_ascii=False)[:500]}")
            self.response_done_event.set()

        else:
            log.debug(f"[Realtime] Event: {event_type}")

    async def wait_for_response(self, timeout=30.0):
        """Wait for the current response to complete. Returns the full text."""
        # Reset event before waiting
        self.response_done_event.clear()
        # Only wait if a response is actually active
        if not self.response_active and not self.response_done_event.is_set():
            return self.current_response_text
        try:
            await asyncio.wait_for(self.response_done_event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            log.warning("[Realtime] Response timeout")
        return self.current_response_text

    async def get_audio_and_clear(self):
        """Get accumulated audio buffer and clear it."""
        audio = bytes(self.audio_buffer)
        self.audio_buffer.clear()
        self.audio_event.clear()
        return audio

    async def drain_audio(self):
        """Wait for and return complete audio from current response."""
        await self.wait_for_response(timeout=30.0)
        return bytes(self.audio_buffer)

    def pop_transcripts(self):
        """Get and clear all user transcripts."""
        transcripts = list(self.user_transcripts)
        self.user_transcripts.clear()
        self.transcript_event.clear()
        return transcripts

    async def close(self):
        """Close the WebSocket connection."""
        if self._recv_task:
            self._recv_task.cancel()
            try:
                await self._recv_task
            except asyncio.CancelledError:
                pass
        if self.ws and not self.ws.closed:
            await self.ws.close()
        if self.session:
            await self.session.close()
        self.connected = False
        log.info("[Realtime] Disconnected")


# ============================================================
# Audio utilities
# ============================================================
def pcm_to_wav(pcm_data, sample_rate=8000, filepath=None):
    """Convert raw PCM (16-bit LE mono) to WAV format."""
    if filepath:
        with wave.open(str(filepath), 'wb') as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm_data)
        return filepath
    return pcm_data


def resample_if_needed(pcm_data, from_rate, to_rate):
    """Simple linear interpolation resampling for PCM 16-bit audio."""
    if from_rate == to_rate:
        return pcm_data
    n_samples = len(pcm_data) // 2
    if n_samples == 0:
        return pcm_data
    samples = struct.unpack(f'<{n_samples}h', pcm_data)
    ratio = to_rate / from_rate
    new_n = int(n_samples * ratio)
    resampled = []
    for i in range(new_n):
        src_idx = i / ratio
        idx = int(src_idx)
        frac = src_idx - idx
        if idx + 1 < n_samples:
            val = int(samples[idx] * (1 - frac) + samples[idx + 1] * frac)
        else:
            val = samples[min(idx, n_samples - 1)]
        resampled.append(max(-32767, min(32767, val)))
    return struct.pack(f'<{len(resampled)}h', *resampled)


# ============================================================
# Call Handler — v8: Realtime API + Scenario Engine + Humanizer
# ============================================================
class CallHandler:
    def __init__(self, esl, uuid, caller_number="", call_data=None):
        self.esl = esl
        self.uuid = uuid
        self.caller_number = caller_number
        self.call_data = call_data or {}
        self.turn_count = 0
        self.max_turns = 20  # v8: from scenario config
        self.active = True
        self.silence_turns = 0
        self.is_playing = False  # Guard for echo prevention
        self.realtime = None
        self._audio_play_task = None
        self._audio_read_task = None
        self._rec_path = None
        self._tts_session = None  # v8.1: shared aiohttp session for Yandex SpeechKit TTS

        # v8: Scenario engine integration
        self.scenario_engine = ScenarioEngine()
        scenario_name = self.call_data.get("scenario", "cold_call")
        self.current_scenario = self.scenario_engine.load(scenario_name)
        if self.current_scenario:
            self.max_turns = self.current_scenario.config.max_turns
            log.info(f"[{self.uuid[:8]}] Loaded scenario: {self.current_scenario.name} "
                     f"(max_turns={self.max_turns}, push_attempts={self.current_scenario.config.push_attempts})")

        # v8: Humanizer integration
        self.humanizer = Humanizer(HumanizerConfig())

        # v8: Echo tracking
        self._last_agent_text = ""

        # v8: Push attempt tracking
        self.push_attempts = 0

    # ------------------------------------------------------------------
    # v8: Echo detection
    # ------------------------------------------------------------------
    def _is_echo(self, transcript: str) -> bool:
        """v8: Check if the transcript is likely an echo of agent's own speech."""
        if not self._last_agent_text or not transcript:
            return False
        # Normalize both texts
        last = self._last_agent_text.lower().strip()
        current = transcript.lower().strip()
        # Check word overlap
        last_words = set(last.split())
        current_words = set(current.split())
        if not last_words:
            return False
        overlap = len(last_words & current_words) / len(last_words)
        if overlap > 0.6:
            log.info(f"[{self.uuid[:8]}] ECHO DETECTED: overlap={overlap:.2f} "
                     f"last='{last[:50]}' current='{current[:50]}'")
            return True
        return False

    # ------------------------------------------------------------------
    # v8: Intent parsing
    # ------------------------------------------------------------------
    def _parse_intent(self, text: str) -> tuple:
        r"""v8: Parse [INTENT:xxx] tag from LLM response. Returns (intent, clean_text).
        v8.1: broadened to accept any intent name (incl. non-Latin), not just \w+."""
        match = re.match(r'^\[INTENT:([^\]]+)\]\s*(.*)', text, re.DOTALL)
        if match:
            return match.group(1).strip(), match.group(2).strip()
        return None, text

    # ------------------------------------------------------------------
    # v8: Intent evaluation
    # ------------------------------------------------------------------
    def _evaluate_intent(self, intent: str) -> str:
        """v8: Evaluate intent via scenario engine and return action string."""
        if not intent or not self.current_scenario:
            return "continue"
        action = self.current_scenario.evaluate_intent(
            intent=intent,
            text="",
            turns=self.turn_count,
            push_attempts=self.push_attempts,
        )
        if action == ScenarioAction.HANGUP:
            return "hangup"
        elif action == ScenarioAction.TRANSFER:
            return "transfer"
        elif action == ScenarioAction.SCHEDULE:
            return "schedule"
        elif action == ScenarioAction.PUSH:
            return "push"
        elif action == ScenarioAction.CALLBACK:
            return "callback"
        return "continue"

    # ------------------------------------------------------------------
    # v8: Humanizer
    # ------------------------------------------------------------------
    @staticmethod
    def _strip_speech_tags(text: str) -> str:
        """v8.1: Aggressively strip ALL control/markup tags that must NEVER be spoken:
        [INTENT:...] (any intent name) and [pause:NNms] markers. Defense-in-depth so
        that even if an intent tag slips past _parse_intent/_humanize, it cannot reach
        the TTS engine."""
        if not text:
            return text
        text = re.sub(r'\[INTENT:[^\]]*\]', '', text)
        text = re.sub(r'\[pause:\d+ms\]', '', text)
        # Collapse stray double spaces left behind by removals
        text = re.sub(r'[ \t]{2,}', ' ', text)
        return text.strip()

    def _humanize_response(self, text: str, context: str = "response") -> str:
        """v8: Apply humanizer to make speech more natural. Remove [pause:XXXms] markers.
        v8.1: also strips [INTENT:...] tags anywhere in the text (not just leading)."""
        if not text:
            return text
        # Humanize (adds filler words, hesitation, etc.)
        text = self.humanizer.humanize(text, context=context)
        # Strip all control/markup tags before TTS
        text = self._strip_speech_tags(text)
        return text

    async def _synthesize_tts(self, text: str) -> tuple:
        """v8.3: Streaming TTS via Yandex SpeechKit with in-memory PCM playback.

        Uses streaming HTTP (stream=True) to receive PCM audio chunks as they arrive,
        writing directly to /dev/shm (RAM-backed tmpfs) instead of disk. This
        eliminates disk I/O and starts writing audio ~15ms earlier than waiting
        for the full HTTP response.

        Returns (wav_path, duration) tuple, or ("", 0.0) on failure.

        v8.1 FIX: Synthesize CLEAN text (intent tags already stripped) to an 8kHz WAV
        using Yandex SpeechKit TTS. This REPLACES playing self.realtime.audio_buffer
        (which had intent tags baked in). Tags are stripped before TTS so they can
        NEVER be spoken."""
        # Final defense-in-depth: guarantee no tags reach TTS
        text = self._strip_speech_tags(text)
        if not text:
            return ("", 0.0)

        endpoint = "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize"
        headers = {"Authorization": f"Api-Key {SPEECHKIT_TTS_API_KEY}"}
        form = {
            "text": text,
            "lang": "ru-RU",
            "voice": REALTIME_VOICE,
            "speed": "1.1",
            "format": "lpcm",
            "sampleRateHertz": str(REALTIME_RATE),
            "folderId": SPEECHKIT_TTS_FOLDER_ID,
        }

        # v8.3: Write to RAM-backed tmpfs (/dev/shm) instead of disk
        wav_path = str(RAMDISK_DIR / f"tts_{self.uuid[:8]}_{self.turn_count}_{int(time.time()*1000)}.wav")

        own_session = False
        session = self._tts_session
        if session is None or session.closed:
            session = aiohttp.ClientSession()
            own_session = True
        try:
            timeout = aiohttp.ClientTimeout(total=15)
            synth_start = time.time()

            # v8.3: Streaming HTTP — receive PCM chunks as they arrive and write
            # directly to /dev/shm WAV file. The WAV header is written first with
            # a placeholder data-size, then PCM chunks are appended as they arrive,
            # and the header is patched with the correct size after completion.
            async with session.post(endpoint, headers=headers, data=form, timeout=timeout) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    log.error(f"[{self.uuid[:8]}] [TTS] SpeechKit HTTP {resp.status}: {body[:300]}")
                    return ("", 0.0)

                total_pcm = 0
                first_chunk_time = None

                with open(wav_path, 'wb') as wf:
                    # Write WAV header (44 bytes) with placeholder data size
                    nchannels = 1
                    sampwidth = 2
                    framerate = REALTIME_RATE
                    byte_rate = framerate * nchannels * sampwidth
                    block_align = nchannels * sampwidth
                    wav_header = (
                        b'RIFF' + struct.pack('<I', 36) + b'WAVE' +
                        b'fmt ' + struct.pack('<IHHIIHH', 16, 1, nchannels,
                            framerate, byte_rate, block_align, sampwidth * 8) +
                        b'data' + struct.pack('<I', 0)  # data size placeholder
                    )
                    wf.write(wav_header)

                    # Stream PCM chunks directly to file as they arrive
                    async for chunk in resp.content.iter_any():
                        if first_chunk_time is None:
                            first_chunk_time = time.time() - synth_start
                        wf.write(chunk)
                        total_pcm += len(chunk)

            if total_pcm < 2:
                log.error(f"[{self.uuid[:8]}] [TTS] Empty PCM from SpeechKit for: '{text[:50]}'")
                try:
                    os.remove(wav_path)
                except OSError:
                    pass
                return ("", 0.0)

            # Patch WAV header with correct data size
            with open(wav_path, 'r+b') as wf:
                wf.seek(4)
                wf.write(struct.pack('<I', 36 + total_pcm))
                wf.seek(40)
                wf.write(struct.pack('<I', total_pcm))

            duration = total_pcm / (REALTIME_RATE * 2)
            total_time = time.time() - synth_start
            fc_str = f"first chunk: {first_chunk_time:.3f}s" if first_chunk_time else "no chunks"
            log.info(f"[{self.uuid[:8]}] [TTS] v8.3 stream: {total_pcm}B ({duration:.1f}s) "
                     f"in {total_time:.3f}s ({fc_str}) for: '{text[:50]}'")
            return (wav_path, duration)
        except Exception as e:
            log.error(f"[{self.uuid[:8]}] [TTS] synthesize error: {e}", exc_info=True)
            try:
                if os.path.exists(wav_path):
                    os.remove(wav_path)
            except OSError:
                pass
            return ("", 0.0)
        finally:
            if own_session and not session.closed:
                await session.close()

    async def play_audio_file(self, wav_path):
        """Play a WAV file to the caller via FreeSWITCH."""
        await self.esl.api(f"uuid_break {self.uuid} all")
        await asyncio.sleep(0.01)
        await self.esl.api(f"uuid_broadcast {self.uuid} {wav_path} aleg")

    async def play_pcm_audio(self, pcm_data, sample_rate=8000):
        """Convert PCM to WAV, play, and wait for completion."""
        if not pcm_data or len(pcm_data) < 2:
            return 0.0

        # v8.3: Write to RAM-backed tmpfs instead of disk
        wav_path = str(RAMDISK_DIR / f"rt_{self.uuid[:8]}_{int(time.time()*1000)}.wav")
        pcm_to_wav(pcm_data, sample_rate, wav_path)

        # Get duration
        with wave.open(wav_path, 'rb') as wf:
            duration = wf.getnframes() / wf.getframerate()

        await self.play_audio_file(wav_path)
        await asyncio.sleep(duration + 0.05)

        # Cleanup
        try:
            os.remove(wav_path)
        except:
            pass

        return duration

    async def _read_call_audio(self):
        """Read audio from FreeSWITCH recording and send to Realtime API.
        Pauses sending while bot audio is being played to avoid echo."""
        frame_size = int(REALTIME_RATE * 0.02) * 2  # 20ms frames = 320 bytes at 8kHz
        last_offset = 44  # Skip WAV header
        read_interval = 0.02  # 20ms

        while self.active and self.realtime and self.realtime.connected:
            await asyncio.sleep(read_interval)

            # Don't send audio to Realtime API while we're playing (prevents echo/barge-in)
            if self.is_playing:
                # Skip to current file position to avoid sending stale/echo audio
                if self._rec_path and os.path.exists(self._rec_path):
                    last_offset = os.path.getsize(self._rec_path)
                continue

            if not self._rec_path or not os.path.exists(self._rec_path):
                continue

            try:
                current_size = os.path.getsize(self._rec_path)
                if current_size <= last_offset:
                    continue

                with open(self._rec_path, 'rb') as f:
                    f.seek(last_offset)
                    new_data = f.read(current_size - last_offset)

                if last_offset < 44 and len(new_data) > 44:
                    new_data = new_data[44 - last_offset:]

                last_offset = current_size

                # Send audio chunks to Realtime API
                if len(new_data) >= frame_size:
                    offset = 0
                    while offset + frame_size <= len(new_data):
                        chunk = new_data[offset:offset + frame_size]
                        await self.realtime.send_audio(chunk)
                        offset += frame_size

                    # Send any remaining partial frame
                    if offset < len(new_data) and len(new_data) - offset >= 160:  # min 10ms
                        await self.realtime.send_audio(new_data[offset:])

            except Exception as e:
                log.debug(f"[{self.uuid[:8]}] Audio read error: {e}")

    async def _play_streaming_audio(self):
        """Play audio chunks as they arrive from Realtime API (streaming playback)."""
        play_epoch = 0
        min_chunk_duration = 0.2  # Accumulate at least 200ms before playing
        min_chunk_bytes = int(REALTIME_RATE * 2 * min_chunk_duration)  # 3200 bytes at 8kHz
        accumulated = bytearray()

        while self.active and self.realtime and self.realtime.connected:
            try:
                # Wait for audio data
                await asyncio.wait_for(self.realtime.audio_event.wait(), timeout=0.5)
                self.realtime.audio_event.clear()

                if not self.active:
                    break

                # Check for barge-in
                if self.realtime.barge_in:
                    self.realtime.barge_in = False
                    accumulated.clear()
                    await self.esl.api(f"uuid_break {self.uuid} all")
                    log.info(f"[{self.uuid[:8]}] Barge-in: stopped playback")
                    continue

                # Collect available audio
                if self.realtime.audio_buffer:
                    accumulated.extend(self.realtime.audio_buffer)
                    self.realtime.audio_buffer.clear()

                # Play when we have enough accumulated
                if len(accumulated) >= min_chunk_bytes or (not self.realtime.response_active and accumulated):
                    if not accumulated:
                        continue

                    # Create WAV and play
                    # v8.3: Write to RAM-backed tmpfs + skip wave.open for duration
                    wav_path = str(RAMDISK_DIR / f"stream_{self.uuid[:8]}_{play_epoch}.wav")
                    _pcm = bytes(accumulated)
                    pcm_to_wav(_pcm, REALTIME_RATE, wav_path)
                    duration = len(_pcm) / (REALTIME_RATE * 2)

                    await self.esl.api(f"uuid_broadcast {self.uuid} {wav_path} aleg")

                    # Wait for this chunk to finish playing
                    await asyncio.sleep(duration + 0.02)
                    play_epoch += 1
                    accumulated.clear()

                    # Cleanup
                    try:
                        os.remove(wav_path)
                    except:
                        pass

            except asyncio.TimeoutError:
                # No audio for 0.5s, check if response is done
                if not self.realtime.response_active and accumulated:
                    # Play remaining audio
                    # v8.3: Write to RAM-backed tmpfs + skip wave.open for duration
                    wav_path = str(RAMDISK_DIR / f"stream_{self.uuid[:8]}_{play_epoch}.wav")
                    _pcm = bytes(accumulated)
                    pcm_to_wav(_pcm, REALTIME_RATE, wav_path)
                    duration = len(_pcm) / (REALTIME_RATE * 2)

                    await self.esl.api(f"uuid_broadcast {self.uuid} {wav_path} aleg")
                    await asyncio.sleep(duration + 0.02)
                    accumulated.clear()
                    play_epoch += 1

                    try:
                        os.remove(wav_path)
                    except:
                        pass
                continue
            except Exception as e:
                log.error(f"[{self.uuid[:8]}] Streaming play error: {e}")

    async def run(self):
        """Main call handler using Yandex Realtime API (event-driven) with v8 enhancements."""
        log.info(f"[{self.uuid[:8]}] === v8 Realtime API call started, caller={self.caller_number} ===")

        self.realtime = RealtimeClient(YANDEX_FOLDER_ID, YANDEX_API_KEY)

        try:
            # 1. Connect to Realtime API
            rt_start = time.time()
            await self.realtime.connect()

            # v8.1: HTTP session for Yandex SpeechKit TTS (we synthesize clean speech
            # ourselves now that Realtime API output is text-only)
            self._tts_session = aiohttp.ClientSession()

            # v8: Build system prompt from scenario engine
            if self.current_scenario:
                system_prompt = self.scenario_engine.build_system_prompt(self.current_scenario)
                log.info(f"[{self.uuid[:8]}] Using scenario prompt: {self.current_scenario.name} "
                         f"({len(system_prompt)} chars)")
            else:
                system_prompt = SYSTEM_PROMPT
                log.info(f"[{self.uuid[:8]}] Using fallback SYSTEM_PROMPT ({len(system_prompt)} chars)")

            # v8: Pass scenario system prompt to session setup
            await self.realtime.setup_session(system_prompt=system_prompt)
            rt_elapsed = time.time() - rt_start
            log.info(f"[{self.uuid[:8]}] Realtime API connected in {rt_elapsed:.2f}s")

            # 2. Start recording the call (FreeSWITCH writes PCM to file, read direction = caller's voice)
            self._rec_path = str(RECORDINGS_DIR / f"call_{self.uuid}.wav")
            await self.esl.api(f"uuid_record {self.uuid} start {self._rec_path} read {MAX_CALL_DURATION}")

            # 3. Start audio forwarding task (FreeSWITCH → Realtime API)
            self._audio_read_task = asyncio.create_task(self._read_call_audio())

            # 4. Kick off the conversation — request initial greeting
            await self.realtime.request_response()

            # 5. Event-driven conversation loop
            call_start = time.time()
            no_response_count = 0

            while self.active and self.turn_count < self.max_turns:
                # Check call duration
                if time.time() - call_start > MAX_CALL_DURATION:
                    log.info(f"[{self.uuid[:8]}] Max call duration reached")
                    break

                # Check if channel still exists
                try:
                    exists = await self.esl.api(f"uuid_exists {self.uuid}")
                    if exists.strip() != "true":
                        log.info(f"[{self.uuid[:8]}] Channel gone")
                        break
                except:
                    break

                # Wait for the next response to complete
                self.realtime.response_done_event.clear()
                
                try:
                    await asyncio.wait_for(self.realtime.response_done_event.wait(), timeout=20.0)
                except asyncio.TimeoutError:
                    no_response_count += 1
                    log.info(f"[{self.uuid[:8]}] No response for 20s (count={no_response_count})")
                    if no_response_count >= 2:
                        log.info(f"[{self.uuid[:8]}] No responses, ending call")
                        break
                    continue

                no_response_count = 0
                response_text = self.realtime.current_response_text

                # v8: Check for echo — compare transcript to last agent text
                # Get latest user transcript for echo check
                latest_transcripts = self.realtime.pop_transcripts()
                if latest_transcripts and self.turn_count > 0:
                    for t in latest_transcripts:
                        if self._is_echo(t):
                            log.info(f"[{self.uuid[:8]}] TURN SKIP: STT heard echo of agent's own speech")
                            self.realtime.current_response_text = ""
                            self.realtime.audio_buffer.clear()
                            self.realtime.user_speech_detected = False
                            # Skip this response entirely — it was triggered by echo
                            response_text = ""
                            break

                # Check if this response was triggered by real user speech (not echo)
                # The first response (greeting) is always valid since we requested it
                is_echo_response = (not self.realtime.user_speech_detected and self.turn_count > 0)

                if is_echo_response:
                    log.info(f"[{self.uuid[:8]}] TURN SKIP: Echo response (no user speech detected): '{response_text[:40]}'")
                    self.realtime.current_response_text = ""
                    self.realtime.audio_buffer.clear()
                    continue

                # v8: Parse intent tag from LLM response
                intent, clean_text = self._parse_intent(response_text)

                # v8: Determine humanization context
                if intent == "greeting":
                    humanize_context = "greeting"
                elif intent in ("farewell",):
                    humanize_context = "farewell"
                elif self.turn_count > 0 and not self.realtime.user_speech_detected:
                    humanize_context = "reprompt"
                else:
                    humanize_context = "response"

                # v8: Humanize the clean text (remove intent tag, add natural speech patterns)
                humanized_text = self._humanize_response(clean_text, context=humanize_context)

                # v8: Store last agent text for echo detection
                if clean_text:
                    self._last_agent_text = clean_text

                self.turn_count += 1
                self.realtime.user_speech_detected = False  # Reset for next turn
                turn_time = time.time() - call_start

                # v8: Log conversation turn clearly
                log.info(f"[{self.uuid[:8]}] ─── TURN {self.turn_count} at {turn_time:.0f}s ───")
                if latest_transcripts:
                    for t in latest_transcripts:
                        log.info(f"[{self.uuid[:8]}]   STT heard: '{t}'")
                log.info(f"[{self.uuid[:8]}]   LLM raw: '{response_text[:80]}'")
                if intent:
                    log.info(f"[{self.uuid[:8]}]   Intent: {intent}")
                log.info(f"[{self.uuid[:8]}]   Humanized TTS: '{humanized_text[:80]}'")

                # Stop any current playback
                if self.is_playing:
                    await self.esl.api(f"uuid_break {self.uuid} all")
                    self.is_playing = False

                # v8.1 FIX: Synthesize CLEAN (intent-tag-stripped) text via Yandex SpeechKit
                # TTS and play that. We NO LONGER play self.realtime.audio_buffer, because that
                # audio was generated by the Realtime API from the raw LLM output (which still
                # contained [INTENT:xxx] tags) and the tag was spoken aloud. Realtime output is
                # now text-only; the tag is parsed+stripped, and only the clean humanized text is
                # sent to TTS — so intent tags can never be spoken.
                play_duration = 0.0
                wav_path = ""
                if humanized_text:
                    # v8.3: _synthesize_tts now returns (wav_path, duration) tuple
                    wav_path, play_duration = await self._synthesize_tts(humanized_text)

                if wav_path and os.path.exists(wav_path):
                    # v8.3: Duration already calculated during synthesis — skip wave.open

                    play_start = time.time()
                    self.is_playing = True  # Mute audio sending to prevent echo

                    await self.esl.api(f"uuid_broadcast {self.uuid} {wav_path} aleg")
                    log.info(f"[{self.uuid[:8]}] Playing {play_duration:.1f}s clean TTS audio")

                    # v8.2: Wait for playback with reduced post-playback silence (0.8s)
                    await asyncio.sleep(play_duration + 0.8)  # v8.2: was + 1.5, reduced to 0.8 for faster response
                    self.is_playing = False

                    # v8: Clear input audio buffer after playback to flush echo audio
                    await self.realtime.clear_input_buffer()

                    # Cleanup
                    try:
                        os.remove(wav_path)
                    except OSError:
                        pass

                    play_elapsed = time.time() - play_start
                    log.info(f"[{self.uuid[:8]}] Turn {self.turn_count} complete: "
                             f"'{humanized_text[:60]}' ({play_elapsed:.1f}s play, {play_duration:.1f}s audio)")
                else:
                    log.info(f"[{self.uuid[:8]}] Turn {self.turn_count}: "
                             f"'{humanized_text[:60]}' (NO TTS AUDIO - text empty or synth failed)")

                if humanized_text:
                    self.silence_turns = 0
                else:
                    self.silence_turns += 1

                # v8: Evaluate intent for call actions (replaces simple keyword farewell detection)
                if intent:
                    action = self._evaluate_intent(intent)
                    log.info(f"[{self.uuid[:8]}] Intent action: {intent} → {action}")

                    if action == "hangup":
                        log.info(f"[{self.uuid[:8]}] Intent evaluation: HANGUP (intent={intent})")
                        await asyncio.sleep(2.0)  # Let audio play out
                        break
                    elif action == "schedule":
                        log.info(f"[{self.uuid[:8]}] Intent evaluation: SCHEDULE (intent={intent})")
                        # TODO: Integrate with Bitrix24 CRM
                        await asyncio.sleep(2.0)
                        break
                    elif action == "transfer":
                        log.info(f"[{self.uuid[:8]}] Intent evaluation: TRANSFER (intent={intent})")
                        # TODO: Implement call transfer via FreeSWITCH
                        await asyncio.sleep(2.0)
                        break
                    elif action == "push":
                        self.push_attempts += 1
                        log.info(f"[{self.uuid[:8]}] Intent evaluation: PUSH attempt {self.push_attempts} (intent={intent})")
                        # The ПОАП prompt in the system prompt will guide the LLM's next response
                    elif action == "callback":
                        log.info(f"[{self.uuid[:8]}] Intent evaluation: CALLBACK (intent={intent})")
                        # TODO: Schedule callback
                        await asyncio.sleep(2.0)
                        break
                else:
                    # v8: Fallback — still check for farewell keywords if no intent tag
                    if response_text and any(w in response_text.lower() for w in
                        ["до свидания", "до свидан", "всего доброго", "всего хорошего", "хорошего дня", "удачи"]):
                        log.info(f"[{self.uuid[:8]}] Farewell detected (keyword fallback), ending call")
                        await asyncio.sleep(2.0)
                        break

                # Too many silent turns
                if self.silence_turns >= MAX_SILENCE_TURNS:
                    log.info(f"[{self.uuid[:8]}] {MAX_SILENCE_TURNS} silent turns, ending call")
                    break

                # Reset for next response
                self.realtime.current_response_text = ""
                self.realtime.audio_buffer.clear()
                self.realtime.audio_event.clear()

                # The server VAD will detect the next user speech and auto-generate a response.
                # We just loop back and wait for response.done again.

            log.info(f"[{self.uuid[:8]}] Call completed, {self.turn_count} turns, "
                     f"{self.push_attempts} push attempts, {time.time()-call_start:.0f}s")

        except Exception as e:
            log.error(f"[{self.uuid[:8]}] Call handler error: {e}", exc_info=True)
        finally:
            self.active = False

            # Cancel background tasks
            for task in [self._audio_read_task]:
                if task and not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass

            # Stop recording
            if self._rec_path:
                try:
                    await self.esl.api(f"uuid_record {self.uuid} stop {self._rec_path}")
                except:
                    pass
                try:
                    os.remove(self._rec_path)
                except:
                    pass

            # v8.1: Close SpeechKit TTS HTTP session
            if self._tts_session and not self._tts_session.closed:
                await self._tts_session.close()
                self._tts_session = None

            # Close Realtime API connection
            if self.realtime:
                await self.realtime.close()

            # Hang up
            try:
                await self.esl.api(f"uuid_kill {self.uuid}")
            except:
                pass

            log.info(f"[{self.uuid[:8]}] === Call handler cleaned up ===")

    def mark_ended(self):
        self.active = False


# ============================================================
# Originate call
# ============================================================
async def originate_call(esl, phone_number):
    cmd = (f"originate "
           f"{{origination_caller_id_number={CALLER_ID},"
           f"origination_caller_id_name=ProKlimat,"
           f"return_ring_ready=true}}"
           f"sofia/gateway/{SIP_PROFILE}/{phone_number} "
           f"&park()")
    log.info(f"[ORIGINATE] Calling {phone_number}...")
    result = await esl.api(cmd)
    log.info(f"[ORIGINATE] Result: {result[:300]}")
    if "+OK" in result:
        match = re.search(r'[\w]{8}-[\w]{4}-[\w]{4}-[\w]{4}-[\w]{12}', result)
        if match:
            return match.group(0)
    return ""


# ============================================================
# Main Agent
# ============================================================
active_calls = {}


async def run_agent():
    log.info("=" * 60)
    log.info("FreeSWITCH AI Sales Agent v8 — Yandex Realtime API + Scenarios + Humanizer")
    log.info(f"Voice: {REALTIME_VOICE}")
    log.info(f"Persona: Евгения/Женя (ПОАП methodology)")
    log.info(f"Audio: {REALTIME_RATE}Hz PCM 16-bit mono")
    log.info(f"Server VAD: threshold={REALTIME_VAD_THRESHOLD}, silence={REALTIME_VAD_SILENCE_MS}ms")
    log.info(f"Model: {REALTIME_MODEL}")
    log.info(f"Echo prevention: input_buffer.clear + 0.8s silence + echo rejection")
    log.info("=" * 60)

    # v8: Initialize scenario engine
    scenario_engine = ScenarioEngine()
    available_scenarios = scenario_engine.list_scenarios()
    log.info(f"Available scenarios: {available_scenarios}")

    esl = ESLClient(ESL_HOST, ESL_PORT, ESL_PASSWORD)
    await esl.connect()
    await esl.subscribe_events()

    log.info("Agent ready. Listening for events...")

    while True:
        try:
            event = await esl.read_event(timeout=1.0)
            if not event:
                await asyncio.sleep(0.1)
                continue

            event_name = event.get("Event-Name", "")
            uuid = event.get("Unique-ID", "")

            if not event_name or not uuid:
                continue

            if event_name == "CHANNEL_ANSWER":
                direction = event.get("Call-Direction", "")
                caller = event.get("Caller-Caller-ID-Number", "")
                log.info(f"[EVENT] ANSWERED: {uuid[:8]} dir={direction} caller={caller}")

                if uuid not in active_calls and direction == "outbound":
                    handler = CallHandler(esl, uuid, caller_number=caller)
                    active_calls[uuid] = handler
                    asyncio.create_task(handler.run())

            elif event_name in ("CHANNEL_HANGUP", "CHANNEL_DESTROY"):
                log.info(f"[EVENT] ENDED: {uuid[:8]}")
                handler = active_calls.pop(uuid, None)
                if handler:
                    handler.mark_ended()

        except ConnectionError:
            log.error("[ESL] Connection lost, reconnecting in 5s...")
            await asyncio.sleep(5)
            try:
                esl = ESLClient(ESL_HOST, ESL_PORT, ESL_PASSWORD)
                await esl.connect()
                await esl.subscribe_events()
            except Exception as e:
                log.error(f"[ESL] Reconnect failed: {e}")
                await asyncio.sleep(10)
        except Exception as e:
            log.error(f"[EVENT] Error: {e}")
            await asyncio.sleep(1)


async def make_test_call():
    esl = ESLClient(ESL_HOST, ESL_PORT, ESL_PASSWORD)
    await esl.connect()
    phone = TARGET_PHONE
    uuid = await originate_call(esl, phone)
    if uuid:
        log.info(f"[TEST] Call originated, UUID={uuid}")
    else:
        log.error("[TEST] Failed to originate call")
    esl.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--call":
        asyncio.run(make_test_call())
    else:
        try:
            asyncio.run(run_agent())
        except KeyboardInterrupt:
            log.info("Agent stopped by user")
