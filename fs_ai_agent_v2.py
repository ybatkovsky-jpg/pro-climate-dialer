#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy telephony route disabled; use middleware ESL or authorized v8 staging")

"""
FreeSWITCH AI Sales Agent v2 — Про Климат
Clean rewrite using raw ESL socket + Yandex SpeechKit + OpenRouter LLM

Architecture:
  1. FreeSWITCH handles SIP/RTP (mod_sofia + Telphin trunk)
  2. Python agent connects via ESL (TCP :8021)
  3. Agent originates calls, plays TTS, records for STT
  4. Yandex SpeechKit for STT (gRPC streaming) / TTS (HTTP)
  5. OpenRouter LLM for AI responses
"""

import asyncio, json, os, sys, signal, logging, time, wave, struct, socket, re
from pathlib import Path
from dotenv import load_dotenv
import aiohttp

# Load .env
load_dotenv("/opt/ai-caller/.env")

# --- Config ---
ESL_HOST = "127.0.0.1"
ESL_PORT = 8021
ESL_PASSWORD = ""
YC_API_KEY = os.getenv("YC_API_KEY", "")
YC_FOLDER_ID = os.getenv("YC_FOLDER_ID", "")

TTS_VOICE = "alena"
TTS_SPEED = 1.1

LLM_API_URL = "https://openrouter.ai/api/v1/chat/completions"
LLM_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
LLM_MODEL = "openai/gpt-4o-mini"

SIP_PROFILE = "telphin"
CALLER_ID = os.getenv("CALLER_ID", "")
TARGET_PHONE = os.getenv("TARGET_PHONE", "")

SOUNDS_DIR = Path("/opt/freeswitch/sounds/custom")
RECORDINGS_DIR = Path("/opt/freeswitch/recordings")

# --- Logging ---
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


# ============================================================
# ESL Client — raw TCP with proper event parsing
# ============================================================
class ESLClient:
    """ESL client using raw TCP sockets with proper framing."""

    def __init__(self, host, port, password):
        self.host = host
        self.port = port
        self.password = password
        self.sock = None
        self._buf = b""
        self._lock = asyncio.Lock()

    async def connect(self):
        """Connect and authenticate to FreeSWITCH ESL."""
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.connect((self.host, self.port))
        self.sock.settimeout(10)

        # Read auth request
        resp = self._read_headers()
        if "auth/request" not in resp.get("Content-Type", ""):
            raise Exception(f"No auth request: {resp}")

        # Authenticate
        self._send(f"auth {self.password}\n\n")
        resp = self._read_headers()
        if "+OK" not in resp.get("Reply-Text", ""):
            raise Exception(f"Auth failed: {resp}")

        log.info("[ESL] Connected and authenticated")

    def _send(self, data):
        self.sock.sendall(data.encode())

    def _read_headers(self):
        """Read ESL headers until double newline."""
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
        """Read event body based on Content-Length."""
        content_length = int(headers.get("Content-Length", 0))
        while len(self._buf) < content_length:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("ESL connection closed")
            self._buf += chunk

        body = self._buf[:content_length].decode('utf-8', errors='replace')
        self._buf = self._buf[content_length:]

        # Parse body headers
        event = dict(headers)
        for line in body.split("\n"):
            if ": " in line:
                key, val = line.split(": ", 1)
                event[key.strip()] = val.strip()
        return event

    async def api(self, cmd):
        """Send API command and get response."""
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

    async def bgapi(self, cmd):
        """Send background API command."""
        async with self._lock:
            self._send(f"bgapi {cmd}\n\n")
            headers = self._read_headers()
            return headers.get("Job-UUID", headers.get("Reply-Text", ""))

    async def subscribe_events(self):
        """Subscribe to relevant events."""
        async with self._lock:
            self._send("event plain CHANNEL_ANSWER CHANNEL_HANGUP CHANNEL_DESTROY CHANNEL_CREATE\n\n")
            headers = self._read_headers()
            log.info(f"[ESL] Subscribed to events: {headers.get('Reply-Text', 'ok')}")

    async def read_event(self, timeout=1.0):
        """Read one event from ESL (non-blocking with timeout)."""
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
# Yandex TTS
# ============================================================
async def yandex_tts(text, output_path):
    """Synthesize speech via Yandex SpeechKit TTS HTTP API."""
    url = "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize"
    headers = {"Authorization": f"Api-Key {YC_API_KEY}"}
    data = {
        "text": text,
        "lang": "ru-RU",
        "voice": TTS_VOICE,
        "speed": str(TTS_SPEED),
        "folderId": YC_FOLDER_ID,
        "format": "lpcm",
        "sampleRateHertz": "8000",
    }

    start = time.time()
    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, data=data,
                                timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status != 200:
                error = await resp.text()
                log.error(f"[TTS] Error {resp.status}: {error[:200]}")
                return False
            pcm_data = await resp.read()

    elapsed = time.time() - start

    # Write as WAV (8kHz, 16-bit, mono)
    with wave.open(str(output_path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(pcm_data)

    log.info(f"[TTS] {elapsed:.2f}s, {len(pcm_data)} bytes -> {output_path}")
    return True


# ============================================================
# Yandex STT (file-based — simplest, most reliable)
# ============================================================
async def yandex_stt(audio_path):
    """File-based STT via Yandex SpeechKit."""
    url = "https://stt.api.cloud.yandex.net/speech/v1/stt:recognize"
    headers = {"Authorization": f"Api-Key {YC_API_KEY}"}

    with wave.open(str(audio_path), 'rb') as wf:
        pcm_data = wf.readframes(wf.getnframes())

    params = {"lang": "ru-RU", "folderId": YC_FOLDER_ID, "format": "lpcm", "sampleRateHertz": "8000"}

    start = time.time()
    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, params=params, data=pcm_data,
                                timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                error = await resp.text()
                log.error(f"[STT] Error {resp.status}: {error[:200]}")
                return ""
            result = await resp.json()

    text = result.get("result", "")
    elapsed = time.time() - start
    log.info(f"[STT] {elapsed:.2f}s: '{text}'")
    return text


# ============================================================
# Yandex STT (streaming gRPC — faster for long utterances)
# ============================================================
async def yandex_stt_streaming(audio_path, timeout=30):
    """Streaming transcription via Yandex SpeechKit STT gRPC."""
    try:
        import grpc
        import yandex.cloud.ai.stt.v2.stt_service_pb2 as stt_pb2
        import yandex.cloud.ai.stt.v2.stt_service_pb2_grpc as stt_pb2_grpc
    except ImportError as e:
        log.warning(f"[STT-gRPC] Not available: {e}, falling back to file-based")
        return await yandex_stt(audio_path)

    ssl_creds = grpc.ssl_channel_credentials()
    channel = grpc.secure_channel("stt.api.cloud.yandex.net:443", ssl_creds)
    stub = stt_pb2_grpc.SttServiceStub(channel)

    def request_iter():
        # IMPORTANT: First message must be config
        spec = stt_pb2.RecognitionSpec(
            audio_encoding=stt_pb2.RecognitionSpec.AudioEncoding.LINEAR16_PCM,
            sample_rate_hertz=8000,
            language_code="ru-RU",
        )
        config = stt_pb2.RecognitionConfig(
            specification=spec,
            folder_id=YC_FOLDER_ID,
        )
        yield stt_pb2.StreamingRecognitionRequest(config=config)
        # Then send audio chunks
        with wave.open(str(audio_path), 'rb') as wf:
            chunk_size = 8000
            while True:
                data = wf.readframes(chunk_size)
                if not data:
                    break
                yield stt_pb2.StreamingRecognitionRequest(audio_content=data)

    try:
        start = time.time()
        responses = stub.StreamingRecognize(
            request_iter(),
            metadata=[("authorization", f"Api-Key {YC_API_KEY}")],
            timeout=timeout,
        )
        final_text = ""
        for response in responses:
            if time.time() - start > timeout:
                break
            for chunk in response.chunks:
                text = chunk.alternatives[0].text if chunk.alternatives else ""
                if chunk.final:
                    final_text = text
                    log.info(f"[STT-gRPC] FINAL: '{final_text}'")
                    return final_text
                else:
                    log.info(f"[STT-gRPC] Partial: '{text}'")
        return final_text
    except Exception as e:
        log.error(f"[STT-gRPC] Error: {e}")
        return await yandex_stt(audio_path)

    ssl_creds = grpc.ssl_channel_credentials()
    channel = grpc.secure_channel("stt.api.cloud.yandex.net:443", ssl_creds)
    stub = stt_pb2_grpc.SttServiceStub(channel)

    def request_iter():
        with wave.open(str(audio_path), 'rb') as wf:
            chunk_size = 8000  # 0.5 seconds at 16kHz
            while True:
                data = wf.readframes(chunk_size // 2)
                if not data:
                    break
                yield stt_pb2.StreamingRecognitionRequest(audio_content=data)

    try:
        start = time.time()
        responses = stub.StreamingRecognize(
            request_iter(),
            metadata=[("authorization", f"Api-Key {YC_API_KEY}")],
            timeout=timeout,
        )

        final_text = ""
        for response in responses:
            if time.time() - start > timeout:
                break
            for chunk in response.chunks:
                text = chunk.alternatives[0].text if chunk.alternatives else ""
                if chunk.final:
                    final_text = text
                    log.info(f"[STT-gRPC] FINAL: '{final_text}'")
                    return final_text
                else:
                    log.info(f"[STT-gRPC] Partial: '{text}'")

        return final_text
    except Exception as e:
        log.error(f"[STT-gRPC] Error: {e}")
        return await yandex_stt(audio_path)


# ============================================================
# LLM Chat
# ============================================================
SYSTEM_PROMPT = """Ты — Саша, менеджер компании "Про Климат".
Ты звонишь клиентам чтобы предложить услуги по установке и обслуживанию климатического оборудования:
кондиционеры, вентиляция, отопление, увлажнители.

Правила:
- Говори коротко, 1-2 предложения за раз (это для телефонного разговора)
- Будь дружелюбным и ненавязчивым
- Если клиент не заинтересован — вежливо заверши звонок
- Если заинтересован — спроси когда удобно подъехать на замер
- Не используй эмодзи и спецсимволы
- Отвечай только текстом, который будет произнесён вслух"""

chat_histories = {}

async def llm_chat(call_id, user_input, state="greeting"):
    """Get AI response from LLM."""
    if call_id not in chat_histories:
        chat_histories[call_id] = [{"role": "system", "content": SYSTEM_PROMPT}]

    chat_histories[call_id].append({"role": "user", "content": user_input})

    start = time.time()
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                LLM_API_URL,
                headers={"Authorization": f"Bearer {LLM_API_KEY}", "Content-Type": "application/json"},
                json={
                    "model": LLM_MODEL,
                    "messages": chat_histories[call_id],
                    "max_tokens": 100,
                    "temperature": 0.7,
                },
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                result = await resp.json()

        reply = result.get("choices", [{}])[0].get("message", {}).get("content", "")
    except Exception as e:
        log.error(f"[LLM] Error: {e}")
        reply = ""

    elapsed = time.time() - start
    log.info(f"[LLM] {elapsed:.2f}s — State: {state}, Reply: '{reply}'")

    if reply:
        chat_histories[call_id].append({"role": "assistant", "content": reply})
    return reply


# ============================================================
# Call Handler
# ============================================================
class CallHandler:
    """Handles a single AI call through FreeSWITCH."""

    def __init__(self, esl, uuid, caller_number=""):
        self.esl = esl
        self.uuid = uuid
        self.caller_number = caller_number
        self.turn_count = 0
        self.max_turns = 10
        self.active = True
        self.state = "greeting"

    async def play_audio(self, wav_path):
        """Play audio file to the caller using uuid_broadcast."""
        # Break any current audio first
        await self.esl.api(f"uuid_break {self.uuid} all")
        await asyncio.sleep(0.1)
        result = await self.esl.api(f"uuid_broadcast {self.uuid} {wav_path} aleg")
        log.info(f"[{self.uuid[:8]}] uuid_broadcast: {result[:200]}")
        return result

    async def start_recording(self):
        """Start recording caller audio for STT."""
        rec_path = str(RECORDINGS_DIR / f"stt_{self.uuid}_{int(time.time())}.wav")
        # Record only the read side (caller's voice, not our TTS)
        result = await self.esl.api(f"uuid_record {self.uuid} start {rec_path} read 8")
        log.info(f"[{self.uuid[:8]}] Recording started: {rec_path}")
        return rec_path

    async def stop_recording(self, rec_path):
        """Stop recording."""
        result = await self.esl.api(f"uuid_record {self.uuid} stop {rec_path}")
        log.info(f"[{self.uuid[:8]}] Recording stopped")

    async def listen(self, max_duration=12):
        """Listen to caller: record for max_duration seconds, then transcribe."""
        # Brief pause to let any echo from TTS fade
        await asyncio.sleep(1.0)
        rec_path = await self.start_recording()
        await asyncio.sleep(max_duration)
        await self.stop_recording(rec_path)
        await asyncio.sleep(0.3)  # Wait for file to flush

        if not os.path.exists(rec_path):
            log.warning(f"[{self.uuid[:8]}] Recording file not found")
            return ""

        # Check if recording has actual audio (not just silence)
        try:
            with wave.open(rec_path, 'rb') as wf:
                frames = wf.readframes(wf.getnframes())
                # Simple energy check: count non-zero samples
                samples = struct.unpack(f'<{len(frames)//2}h', frames)
                energy = sum(abs(s) for s in samples) / len(samples) if samples else 0
                if energy < 50:
                    log.info(f"[{self.uuid[:8]}] Silence detected (energy={energy:.0f})")
                    return ""
                log.info(f"[{self.uuid[:8]}] Audio energy={energy:.0f}, transcribing...")
        except Exception as e:
            log.warning(f"[{self.uuid[:8]}] Recording analysis error: {e}")
            return ""

        text = await yandex_stt_streaming(rec_path)
        if not text:
            text = await yandex_stt(rec_path)
        return text

    async def run(self):
        """Main call dialog loop."""
        log.info(f"[{self.uuid[:8]}] === Call handler started, caller={self.caller_number} ===")

        try:
            while self.turn_count < self.max_turns and self.active:
                self.turn_count += 1
                turn_start = time.time()
                log.info(f"[{self.uuid[:8]}] === Turn {self.turn_count}, state={self.state} ===")

                if self.state == "greeting":
                    user_input = "Начни звонок. Представься как Саша из Про Климат. Спроси, удобно ли говорить."
                else:
                    log.info(f"[{self.uuid[:8]}] Listening...")
                    user_input = await self.listen(max_duration=12)
                    log.info(f"[{self.uuid[:8]}] Heard: '{user_input}'")

                    if not user_input or not user_input.strip():
                        if self.turn_count >= 4:
                            user_input = "Клиент молчит уже несколько раз. Вежливо заверши звонок."
                            self.state = "ending"
                        else:
                            user_input = "Клиент молчит. Перезадай вопрос или уточни, слышно ли тебя."

                reply = await llm_chat(self.uuid, user_input, self.state)
                if not reply:
                    log.error(f"[{self.uuid[:8]}] LLM returned empty, ending call")
                    break

                # TTS
                wav_path = str(SOUNDS_DIR / f"t{self.turn_count}_{self.uuid[:8]}.wav")
                tts_ok = await yandex_tts(reply, wav_path)
                if not tts_ok:
                    log.error(f"[{self.uuid[:8]}] TTS failed, ending call")
                    break

                # Play audio
                log.info(f"[{self.uuid[:8]}] Playing: {wav_path}")
                await self.play_audio(wav_path)

                # Wait for playback to finish
                with wave.open(wav_path, 'rb') as wf:
                    duration = wf.getnframes() / wf.getframerate()
                log.info(f"[{self.uuid[:8]}] Audio duration: {duration:.1f}s")
                await asyncio.sleep(duration + 1.0)

                turn_elapsed = time.time() - turn_start
                log.info(f"[{self.uuid[:8]}] Turn {self.turn_count} done in {turn_elapsed:.1f}s")

                if self.state == "greeting":
                    self.state = "listening"
                elif any(w in reply.lower() for w in ["до свидания", "до свидан", "всего доброго", "всего хорошего"]):
                    log.info(f"[{self.uuid[:8]}] Farewell detected, ending call")
                    break

        except Exception as e:
            log.error(f"[{self.uuid[:8]}] Call handler error: {e}", exc_info=True)
        finally:
            log.info(f"[{self.uuid[:8]}] === Call ended, {self.turn_count} turns ===")
            chat_histories.pop(self.uuid, None)

            # Hangup the call
            try:
                await self.esl.api(f"uuid_kill {self.uuid}")
            except:
                pass

    def mark_ended(self):
        self.active = False


# ============================================================
# Originate call
# ============================================================
async def originate_call(esl, phone_number):
    """Originate an outbound call via FreeSWITCH Sofia SIP profile.
    Returns the UUID of the channel on success, empty string on failure."""
    cmd = (f"originate "
           f"{{origination_caller_id_number={CALLER_ID},"
           f"origination_caller_id_name=ProKlimat,"
           f""
           f"return_ring_ready=true}}"
           f"sofia/gateway/{SIP_PROFILE}/{phone_number} "
           f"&park()")

    log.info(f"[ORIGINATE] Calling {phone_number}...")
    result = await esl.api(cmd)
    log.info(f"[ORIGINATE] Result: {result[:300]}")

    # Extract UUID from result like "+OK 4248e97b-c200-4e57-955e-7001685fe8e7"
    if "+OK" in result:
        match = re.search(r'[\w]{8}-[\w]{4}-[\w]{4}-[\w]{4}-[\w]{12}', result)
        if match:
            return match.group(0)
    return ""


# ============================================================
# Main Agent — event-driven loop
# ============================================================
active_calls = {}

async def run_agent():
    """Main agent loop: listen for events and handle calls."""
    log.info("=" * 60)
    log.info("FreeSWITCH AI Sales Agent v2 starting...")
    log.info(f"ESL: {ESL_HOST}:{ESL_PORT}")
    log.info(f"YC API Key: {YC_API_KEY[:8]}...")
    log.info(f"LLM: {LLM_MODEL}")
    log.info("=" * 60)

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
                log.info(f"[EVENT] Channel ANSWERED: {uuid[:8]} dir={direction} caller={caller}")

                if uuid not in active_calls and direction == "outbound":
                    handler = CallHandler(esl, uuid, caller_number=caller)
                    active_calls[uuid] = handler
                    asyncio.create_task(handler.run())

            elif event_name in ("CHANNEL_HANGUP", "CHANNEL_DESTROY"):
                log.info(f"[EVENT] Channel ENDED: {uuid[:8]}")
                handler = active_calls.pop(uuid, None)
                if handler:
                    handler.mark_ended()

        except ConnectionError:
            log.error("[ESL] Connection lost, reconnecting in 5s...")
            await asyncio.sleep(5)
            try:
                await esl.connect()
                await esl.subscribe_events()
            except Exception as e:
                log.error(f"[ESL] Reconnect failed: {e}")
                await asyncio.sleep(10)
        except Exception as e:
            log.error(f"[EVENT] Error: {e}")
            await asyncio.sleep(1)


async def make_test_call():
    """Make a test outbound call."""
    esl = ESLClient(ESL_HOST, ESL_PORT, ESL_PASSWORD)
    await esl.connect()

    phone = TARGET_PHONE
    uuid = await originate_call(esl, phone)
    if uuid:
        log.info(f"[TEST] Call originated, UUID={uuid}")
        # Wait for answer
        await asyncio.sleep(5)
        # Check channel status
        status = await esl.api(f"uuid_exists {uuid}")
        log.info(f"[TEST] Channel exists: {status}")

        # Start handler
        handler = CallHandler(esl, uuid, caller_number=phone)
        active_calls[uuid] = handler
        await handler.run()
    else:
        log.error("[TEST] Failed to originate call")

    esl.close()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--call":
        # Make a test call
        asyncio.run(make_test_call())
    else:
        # Run as event listener daemon
        try:
            asyncio.run(run_agent())
        except KeyboardInterrupt:
            log.info("Agent stopped by user")




