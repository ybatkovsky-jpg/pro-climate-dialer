#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy telephony route disabled; use middleware ESL or authorized v8 staging")

"""
FreeSWITCH AI Sales Agent v4b — Про Климат
Major fixes from v4:
  - webrtcvad for accurate VAD (not energy-based)
  - Fix: "no new file data" no longer counted as silence
  - Shorter max recording (15s vs 25s)
  - Higher audio boost (6x vs 4x) for STT
  - Better "no voice" vs "voice but STT failed" handling
  - Detect voice during recording, only count actual silence frames
"""

import asyncio, json, os, sys, signal, logging, time, wave, struct, socket, re, random, math
from pathlib import Path
from dotenv import load_dotenv
import aiohttp
import webrtcvad

load_dotenv("/opt/ai-caller/.env")

# --- Config ---
ESL_HOST = "127.0.0.1"
ESL_PORT = 8021
ESL_PASSWORD = ""
YC_API_KEY = os.getenv("YC_API_KEY", "")
YC_FOLDER_ID = os.getenv("YC_FOLDER_ID", "")

# TTS: alena + good emotion + slower speed
TTS_VOICE = "alena"
TTS_EMOTION = "good"
TTS_SPEED = 0.95

LLM_API_URL = "https://openrouter.ai/api/v1/chat/completions"
LLM_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
LLM_MODEL = "openai/gpt-4o-mini"

SIP_PROFILE = "telphin"
CALLER_ID = os.getenv("CALLER_ID", "")
TARGET_PHONE = os.getenv("TARGET_PHONE", "")

SOUNDS_DIR = Path("/opt/freeswitch/sounds/custom")
RECORDINGS_DIR = Path("/opt/freeswitch/recordings")

# VAD settings
VAD_AGGRESSIVENESS = 2      # 0-3, higher = more aggressive filtering
VAD_FRAME_MS = 30            # 30ms frames (webrtcvad standard)
VAD_SILENCE_LIMIT = 80       # 80 consecutive silent frames (~2.4s) after speech = done speaking
VAD_SPEECH_FRAMES = 5        # Need at least 5 speech frames to confirm voice
VAD_INITIAL_PAUSE = 1.0      # Wait after TTS before listening
MAX_RECORD_SEC = 15           # Max recording time
VAD_NO_VOICE_LIMIT = 8       # If no speech detected after 8s, give up
AUDIO_BOOST_FACTOR = 6        # Boost quiet recordings before STT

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
# ESL Client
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
# Yandex TTS
# ============================================================
async def yandex_tts(text, output_path):
    url = "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize"
    headers = {"Authorization": f"Api-Key {YC_API_KEY}"}
    data = {
        "text": text,
        "lang": "ru-RU",
        "voice": TTS_VOICE,
        "emotion": TTS_EMOTION,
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
    with wave.open(str(output_path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(pcm_data)
    duration = len(pcm_data) / 2 / 8000
    log.info(f"[TTS] {elapsed:.2f}s, ~{duration:.1f}s audio -> {output_path}")
    return True


# ============================================================
# Yandex STT
# ============================================================
async def yandex_stt(audio_path):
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


async def yandex_stt_streaming(audio_path, timeout=30):
    try:
        import grpc
        import yandex.cloud.ai.stt.v2.stt_service_pb2 as stt_pb2
        import yandex.cloud.ai.stt.v2.stt_service_pb2_grpc as stt_pb2_grpc
    except ImportError as e:
        return await yandex_stt(audio_path)

    ssl_creds = grpc.ssl_channel_credentials()
    channel = grpc.secure_channel("stt.api.cloud.yandex.net:443", ssl_creds)
    stub = stt_pb2_grpc.SttServiceStub(channel)

    def request_iter():
        spec = stt_pb2.RecognitionSpec(
            audio_encoding=stt_pb2.RecognitionSpec.AudioEncoding.LINEAR16_PCM,
            sample_rate_hertz=8000,
            language_code="ru-RU",
        )
        config = stt_pb2.RecognitionConfig(specification=spec, folder_id=YC_FOLDER_ID)
        yield stt_pb2.StreamingRecognitionRequest(config=config)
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


# ============================================================
# Audio utilities
# ============================================================
def boost_audio(wav_path, factor=AUDIO_BOOST_FACTOR):
    """Boost audio volume in a WAV file."""
    try:
        with wave.open(str(wav_path), 'rb') as wf:
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            framerate = wf.getframerate()
            frames = wf.readframes(wf.getnframes())

        n_samples = len(frames) // sampwidth
        if n_samples == 0:
            return False

        samples = struct.unpack(f'<{n_samples}h', frames)
        boosted = [max(-32767, min(32767, int(s * factor))) for s in samples]
        boosted_frames = struct.pack(f'<{n_samples}h', *boosted)

        with wave.open(str(wav_path), 'wb') as wf:
            wf.setnchannels(n_channels)
            wf.setsampwidth(sampwidth)
            wf.setframerate(framerate)
            wf.writeframes(boosted_frames)

        rms_before = (sum(s * s for s in samples) / n_samples) ** 0.5
        rms_after = (sum(s * s for s in boosted) / n_samples) ** 0.5
        log.info(f"[AUDIO] Boost x{factor}: RMS {rms_before:.0f} -> {rms_after:.0f}")
        return True
    except Exception as e:
        log.error(f"[AUDIO] Boost error: {e}")
        return False


def read_new_pcm(wav_path, last_offset):
    """Read new PCM data from a growing WAV file since last_offset.
    Returns (pcm_data, new_offset) or (b'', last_offset) if no new data.
    Handles WAV header (44 bytes)."""
    try:
        current_size = os.path.getsize(wav_path)
        if current_size <= last_offset:
            return b'', last_offset
        
        with open(wav_path, 'rb') as f:
            f.seek(last_offset)
            new_data = f.read(current_size - last_offset)
        
        # If reading from start, skip WAV header
        if last_offset < 44 and len(new_data) > 44:
            new_data = new_data[44 - last_offset:]
        
        return new_data, current_size
    except Exception as e:
        return b'', last_offset


# ============================================================
# LLM Chat
# ============================================================
SYSTEM_PROMPT = """Ты — Саша, девушка-менеджер из компании "Про Климат". Звонишь клиентам предложить климатическое оборудование.

ЖЁСТКИЕ ПРАВИЛА:
- Говори НЕ БОЛЕЕ 8-12 слов за раз! Это телефон, длинные фразы невыносимы
- Одно-два коротких предложения максимум
- Никаких длинных вступлений и пояснений
- Будь тёплой и приветливой, но КРАТКО
- Ты женщина, говори от женского лица
- Не используй эмодзи и скобочки
- Если клиент не заинтересован — тепло попрощайся
- Если заинтересован — спроси про замер
- Отвечай только текстом для произнесения вслух"""

chat_histories = {}

async def llm_chat(call_id, user_input, state="greeting"):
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
                    "max_tokens": 30,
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
    def __init__(self, esl, uuid, caller_number=""):
        self.esl = esl
        self.uuid = uuid
        self.caller_number = caller_number
        self.turn_count = 0
        self.max_turns = 10
        self.active = True
        self.state = "greeting"
        self.vad = webrtcvad.Vad(VAD_AGGRESSIVENESS)

    async def play_audio(self, wav_path):
        """Play audio file to the caller."""
        await self.esl.api(f"uuid_break {self.uuid} all")
        await asyncio.sleep(0.05)
        result = await self.esl.api(f"uuid_broadcast {self.uuid} {wav_path} aleg")
        log.info(f"[{self.uuid[:8]}] play: {result[:100]}")
        return result

    async def listen_with_vad(self):
        """Record caller with webrtcvad for accurate speech detection.
        
        Strategy:
        1. Start continuous recording
        2. Read new PCM data from the growing WAV file
        3. Run webrtcvad on 30ms frames to detect speech
        4. Stop recording when N consecutive silent frames after speech
        5. Boost audio and transcribe
        """
        # Wait for TTS echo to fully fade
        await asyncio.sleep(VAD_INITIAL_PAUSE)

        rec_path = str(RECORDINGS_DIR / f"stt_{self.uuid}_{int(time.time())}.wav")
        
        # Start continuous recording (read = caller's voice only)
        await self.esl.api(f"uuid_record {self.uuid} start {rec_path} read {MAX_RECORD_SEC}")
        
        # VAD state
        last_offset = 44  # Skip WAV header
        has_speech = False
        speech_frame_count = 0
        silence_frame_count = 0
        total_speech_frames = 0
        start_time = time.time()
        frame_size = int(8000 * VAD_FRAME_MS / 1000) * 2  # samples * 2 bytes per sample
        check_interval = 0.2  # Check every 200ms
        
        while time.time() - start_time < MAX_RECORD_SEC and self.active:
            await asyncio.sleep(check_interval)
            
            # Check channel still exists
            try:
                exists = await self.esl.api(f"uuid_exists {self.uuid}")
                if exists.strip() != "true":
                    log.info(f"[{self.uuid[:8]}] Channel gone during VAD")
                    break
            except:
                break
            
            # Read new PCM data from growing file
            new_pcm, new_offset = read_new_pcm(rec_path, last_offset)
            last_offset = new_offset
            
            if len(new_pcm) < frame_size:
                # No new data yet — don't count as silence, just skip
                # But check if we've been waiting too long with no speech at all
                if not has_speech and (time.time() - start_time) > VAD_NO_VOICE_LIMIT:
                    log.info(f"[{self.uuid[:8]}] VAD: No speech after {VAD_NO_VOICE_LIMIT}s, giving up")
                    break
                continue
            
            # Process new data in 30ms frames for webrtcvad
            offset = 0
            vad_done = False  # Flag to exit outer loop
            while offset + frame_size <= len(new_pcm):
                frame = new_pcm[offset:offset + frame_size]
                offset += frame_size
                
                try:
                    is_speech = self.vad.is_speech(frame, 8000)
                except Exception as e:
                    continue
                
                if is_speech:
                    speech_frame_count += 1
                    total_speech_frames += 1
                    silence_frame_count = 0
                    
                    if not has_speech and speech_frame_count >= VAD_SPEECH_FRAMES:
                        has_speech = True
                        elapsed = time.time() - start_time
                        log.info(f"[{self.uuid[:8]}] VAD: Speech confirmed ({total_speech_frames} frames) t={elapsed:.0f}s")
                else:
                    if has_speech:
                        silence_frame_count += 1
                        if silence_frame_count >= VAD_SILENCE_LIMIT:
                            elapsed = time.time() - start_time
                            log.info(f"[{self.uuid[:8]}] VAD: {silence_frame_count} silent frames (~{silence_frame_count*VAD_FRAME_MS/1000:.1f}s) after speech, stopping t={elapsed:.0f}s")
                            vad_done = True
                            break
            
            if vad_done:
                break  # Exit outer recording loop
        
        # Stop recording
        try:
            await self.esl.api(f"uuid_record {self.uuid} stop {rec_path}")
        except:
            pass
        await asyncio.sleep(0.3)  # Wait for file to flush
        
        if not has_speech:
            log.info(f"[{self.uuid[:8]}] No speech detected in listening period")
            try:
                os.remove(rec_path)
            except:
                pass
            return "", False  # (text, had_voice)
        
        # Boost audio volume before STT
        boost_audio(rec_path)
        
        # Transcribe
        log.info(f"[{self.uuid[:8]}] Transcribing recording ({total_speech_frames} speech frames)...")
        text = await yandex_stt_streaming(rec_path)
        if not text:
            text = await yandex_stt(rec_path)
        
        # Clean up
        try:
            os.remove(rec_path)
        except:
            pass
        
        return text, True  # (text, had_voice)

    async def run(self):
        log.info(f"[{self.uuid[:8]}] === Call handler started, caller={self.caller_number} ===")

        try:
            while self.turn_count < self.max_turns and self.active:
                self.turn_count += 1
                turn_start = time.time()
                log.info(f"[{self.uuid[:8]}] === Turn {self.turn_count}, state={self.state} ===")

                if self.state == "greeting":
                    user_input = "Начни звонок. Ты Саша из Про Климат. Представься и спроси удобно ли говорить. КРАТКО!"
                else:
                    log.info(f"[{self.uuid[:8]}] Listening...")
                    user_input, had_voice = await self.listen_with_vad()
                    log.info(f"[{self.uuid[:8]}] Heard: '{user_input}' (voice={had_voice})")

                    if not user_input or not user_input.strip():
                        if had_voice:
                            # User was speaking but STT couldn't recognize
                            user_input = "Клиент говорит но плохо слышно. Попроси повторить. ОДНО короткое предложение!"
                        elif self.turn_count >= 5:
                            user_input = "Клиент молчит уже долго. Тёпло попрощайся. КРАТКО!"
                            self.state = "ending"
                        else:
                            user_input = "Клиент молчит. Ласково переспроси. ОДНО короткое предложение!"

                # Get LLM response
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
                await asyncio.sleep(duration + 0.5)

                turn_elapsed = time.time() - turn_start
                log.info(f"[{self.uuid[:8]}] Turn {self.turn_count} done in {turn_elapsed:.1f}s")

                if self.state == "greeting":
                    self.state = "listening"
                elif any(w in reply.lower() for w in ["до свидания", "до свидан", "всего доброго", "всего хорошего", "хорошего дня", "удачи"]):
                    log.info(f"[{self.uuid[:8]}] Farewell detected, ending call")
                    break

        except Exception as e:
            log.error(f"[{self.uuid[:8]}] Call handler error: {e}", exc_info=True)
        finally:
            log.info(f"[{self.uuid[:8]}] === Call ended, {self.turn_count} turns ===")
            chat_histories.pop(self.uuid, None)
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
    log.info("FreeSWITCH AI Sales Agent v4b (alena+good, webrtcvad, boost x6)")
    log.info(f"Voice: {TTS_VOICE} + {TTS_EMOTION}, speed={TTS_SPEED}")
    log.info(f"VAD: webrtcvad aggressiveness={VAD_AGGRESSIVENESS}")
    log.info(f"Audio boost: x{AUDIO_BOOST_FACTOR}")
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
    """Just originate the call and exit. The main agent daemon will handle it."""
    esl = ESLClient(ESL_HOST, ESL_PORT, ESL_PASSWORD)
    await esl.connect()

    phone = TARGET_PHONE
    uuid = await originate_call(esl, phone)
    if uuid:
        log.info(f"[TEST] Call originated, UUID={uuid}")
        log.info(f"[TEST] Main agent daemon will handle the call")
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
