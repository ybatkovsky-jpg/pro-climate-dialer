#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy telephony route disabled; use middleware ESL or authorized v8 staging")

"""
FreeSWITCH AI Sales Agent v3 — Про Климат
Improved: VAD, filler phrases, cheerful female voice (jane+good), fast responses

Key improvements over v2:
  - VAD-based recording: stops when caller goes silent (not fixed 12s)
  - Filler phrases: plays "дайте подумаю" while LLM/TTS generates
  - Voice: jane + emotion=good (cheerful female)
  - Female identity: Саша is a woman
  - Warm personality: praises, encourages, makes people smile
"""

import asyncio, json, os, sys, signal, logging, time, wave, struct, socket, re, random
from pathlib import Path
from dotenv import load_dotenv
import aiohttp

load_dotenv("/opt/ai-caller/.env")

# --- Config ---
ESL_HOST = "127.0.0.1"
ESL_PORT = 8021
ESL_PASSWORD = ""
YC_API_KEY = os.getenv("YC_API_KEY", "")
YC_FOLDER_ID = os.getenv("YC_FOLDER_ID", "")

TTS_VOICE = "jane"
TTS_EMOTION = "good"
TTS_SPEED = 1.2

LLM_API_URL = "https://openrouter.ai/api/v1/chat/completions"
LLM_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
LLM_MODEL = "openai/gpt-4o-mini"

SIP_PROFILE = "telphin"
CALLER_ID = os.getenv("CALLER_ID", "")
TARGET_PHONE = os.getenv("TARGET_PHONE", "")

SOUNDS_DIR = Path("/opt/freeswitch/sounds/custom")
RECORDINGS_DIR = Path("/opt/freeswitch/recordings")

# VAD settings
VAD_CHUNK_SEC = 1       # Record in 1-second chunks for faster VAD
VAD_SILENCE_CHUNKS = 3  # 3 silent chunks (3 seconds) before stopping
VAD_ENERGY_THRESHOLD = 80  # Energy threshold for "silence"
MAX_RECORD_SEC = 20     # Max recording time regardless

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
# Pre-generate filler phrases at startup
# ============================================================
FILLER_PHRASES = [
    "Так, поняла вас...",
    "Дайте секунду, сейчас посмотрю...",
    "Хм, отличный вопрос, подумаю...",
    "Одну секундочку...",
    "Так, давайте уточню детали...",
    "Секундочку, сейчас проверю...",
    "Ой, интересный вопрос, сейчас...",
    "Минуточку, подскажите...",
]
FILLER_FILES = []

async def pregenerate_fillers():
    """Pre-generate filler phrase WAV files."""
    global FILLER_FILES
    for i, phrase in enumerate(FILLER_PHRASES):
        path = str(SOUNDS_DIR / f"filler_{i}.wav")
        if os.path.exists(path):
            FILLER_FILES.append(path)
            continue
        ok = await yandex_tts(phrase, path)
        if ok:
            FILLER_FILES.append(path)
    log.info(f"[FILLERS] {len(FILLER_FILES)} filler phrases ready")


def get_random_filler():
    """Get a random filler WAV file path."""
    if FILLER_FILES:
        return random.choice(FILLER_FILES)
    return None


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
    log.info(f"[TTS] {elapsed:.2f}s, {len(pcm_data)} bytes -> {output_path}")
    return True


# ============================================================
# Yandex STT (file-based + gRPC streaming with fallback)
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
        config = stt_pb2.RecognitionConfig(
            specification=spec,
            folder_id=YC_FOLDER_ID,
        )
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
# LLM Chat
# ============================================================
SYSTEM_PROMPT = """Ты — Саша, девушка-менеджер из компании "Про Климат". Ты звонишь клиентам чтобы предложить услуги по установке и обслуживанию климатического оборудования: кондиционеры, вентиляция, отопление, увлажнители.

Твои черты характера:
- Ты очень позитивная и весёлая! Говоришь с энтузиазмом и радостью
- Тебе нравится общаться с людьми, ты искренне интересуешься ими
- Ты хвалишь собеседника: "Отличный выбор!", "У вас хороший вкус!", "Вы очень грамотно подходите к этому вопросу!"
- Используешь ласковые и тёплые слова: "конечно", "с удовольствием", "обязательно"
- Если клиент сомневается — подбадриваешь: "Не переживайте, мы всё сделаем как надо!", "Это проще чем кажется!"

Правила:
- Говори ОЧЕНЬ КОРОТКО: максимум 1-2 коротких предложения за раз! Это телефонный разговор, длинные фразы раздражают
- Никогда не говори больше 15 слов за один раз
- Будь дружелюбной и ненавязчивой
- Если клиент не заинтересован — вежливо и тепло заверши звонок, пожелай хорошего дня
- Если заинтересован — спроси когда удобно подъехать на замер
- НЕ используй эмодзи, скобочки и спецсимволы
- Отвечай ТОЛЬКО текстом, который будет произнесён вслух
- Ты женщина, обращайся к себе женского рода"""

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
                    "max_tokens": 60,
                    "temperature": 0.8,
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
# Audio Energy Analysis (for VAD)
# ============================================================
def audio_energy(wav_path):
    """Calculate RMS energy of a WAV file."""
    try:
        with wave.open(str(wav_path), 'rb') as wf:
            frames = wf.readframes(wf.getnframes())
            n_samples = len(frames) // 2
            if n_samples == 0:
                return 0
            samples = struct.unpack(f'<{n_samples}h', frames)
            rms = (sum(s * s for s in samples) / n_samples) ** 0.5
            return rms
    except Exception as e:
        log.warning(f"[VAD] Energy analysis error: {e}")
        return 0


def chunk_energy(wav_path, chunk_sec=2):
    """Get energy for each chunk of the WAV file."""
    try:
        with wave.open(str(wav_path), 'rb') as wf:
            framerate = wf.getframerate()
            chunk_frames = framerate * chunk_sec
            n_channels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            energies = []
            while True:
                frames = wf.readframes(chunk_frames)
                if not frames:
                    break
                n_samples = len(frames) // (sampwidth)
                if n_samples == 0:
                    break
                samples = struct.unpack(f'<{n_samples}h', frames)
                rms = (sum(s * s for s in samples) / n_samples) ** 0.5
                energies.append(rms)
            return energies
    except Exception as e:
        log.warning(f"[VAD] Chunk analysis error: {e}")
        return []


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
        self._filler_task = None

    async def play_audio(self, wav_path):
        """Play audio file to the caller."""
        await self.esl.api(f"uuid_break {self.uuid} all")
        await asyncio.sleep(0.05)
        result = await self.esl.api(f"uuid_broadcast {self.uuid} {wav_path} aleg")
        log.info(f"[{self.uuid[:8]}] play: {result[:100]}")
        return result

    async def play_filler(self):
        """Play a filler phrase while waiting for LLM/TTS."""
        filler = get_random_filler()
        if filler:
            log.info(f"[{self.uuid[:8]}] Playing filler: {filler}")
            await self.esl.api(f"uuid_break {self.uuid} all")
            await asyncio.sleep(0.05)
            await self.esl.api(f"uuid_broadcast {self.uuid} {filler} aleg")

    async def stop_filler(self):
        """Stop any current filler playback."""
        try:
            await self.esl.api(f"uuid_break {self.uuid} all")
        except:
            pass

    async def listen_with_vad(self):
        """Record caller with VAD: stop recording when silence is detected.
        Uses a chunk-based approach: record short segments, check energy, 
        stop after consecutive silent chunks."""
        # Brief pause after TTS playback for echo to fade
        await asyncio.sleep(0.5)

        all_pcm = b""
        has_voice = False
        silent_chunks = 0
        total_chunks = 0
        max_chunks = MAX_RECORD_SEC // VAD_CHUNK_SEC
        start_time = time.time()

        while total_chunks < max_chunks and self.active:
            # Record a short chunk using uuid_record with limit
            chunk_path = str(RECORDINGS_DIR / f"vad_{self.uuid}_{total_chunks}.wav")
            
            # Record for VAD_CHUNK_SEC seconds
            await self.esl.api(f"uuid_record {self.uuid} start {chunk_path} read 8")
            await asyncio.sleep(VAD_CHUNK_SEC)
            await self.esl.api(f"uuid_record {self.uuid} stop {chunk_path}")
            await asyncio.sleep(0.1)

            total_chunks += 1

            # Check channel still exists
            exists = await self.esl.api(f"uuid_exists {self.uuid}")
            if exists.strip() != "true":
                log.info(f"[{self.uuid[:8]}] Channel gone during VAD")
                break

            # Analyze chunk energy
            if not os.path.exists(chunk_path):
                silent_chunks += 1
                continue

            try:
                energy = audio_energy(chunk_path)
                elapsed = time.time() - start_time
                
                if energy > VAD_ENERGY_THRESHOLD:
                    has_voice = True
                    silent_chunks = 0
                    # Accumulate PCM data
                    with wave.open(chunk_path, 'rb') as wf:
                        all_pcm += wf.readframes(wf.getnframes())
                    log.info(f"[{self.uuid[:8]}] VAD: energy={energy:.0f} (voice) chunk={total_chunks} t={elapsed:.0f}s")
                else:
                    silent_chunks += 1
                    # Also accumulate silence chunks (for context)
                    if has_voice:
                        with wave.open(chunk_path, 'rb') as wf:
                            all_pcm += wf.readframes(wf.getnframes())
                    log.info(f"[{self.uuid[:8]}] VAD: energy={energy:.0f} (silence #{silent_chunks}) chunk={total_chunks} t={elapsed:.0f}s")

                    # Stop after N silent chunks, but only after hearing some voice
                    if has_voice and silent_chunks >= VAD_SILENCE_CHUNKS:
                        log.info(f"[{self.uuid[:8]}] VAD: {silent_chunks} silent chunks after voice, stopping")
                        break
            except Exception as e:
                log.warning(f"[{self.uuid[:8]}] VAD chunk error: {e}")
                silent_chunks += 1

            # Clean up chunk file
            try:
                os.remove(chunk_path)
            except:
                pass

        # Clean up remaining chunk files
        for i in range(total_chunks, total_chunks + 5):
            try:
                os.remove(str(RECORDINGS_DIR / f"vad_{self.uuid}_{i}.wav"))
            except:
                pass

        if not has_voice or not all_pcm:
            log.info(f"[{self.uuid[:8]}] No voice detected in {total_chunks} chunks")
            return ""

        # Combine all PCM into a single WAV for STT
        final_path = str(RECORDINGS_DIR / f"stt_{self.uuid}_{int(time.time())}.wav")
        with wave.open(final_path, 'wb') as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(8000)
            wf.writeframes(all_pcm)

        log.info(f"[{self.uuid[:8]}] Combined {total_chunks} chunks, transcribing...")
        text = await yandex_stt_streaming(final_path)
        if not text:
            text = await yandex_stt(final_path)

        # Clean up
        try:
            os.remove(final_path)
        except:
            pass

        return text

    async def run(self):
        log.info(f"[{self.uuid[:8]}] === Call handler started, caller={self.caller_number} ===")

        try:
            while self.turn_count < self.max_turns and self.active:
                self.turn_count += 1
                turn_start = time.time()
                log.info(f"[{self.uuid[:8]}] === Turn {self.turn_count}, state={self.state} ===")

                if self.state == "greeting":
                    user_input = "Начни звонок. Ты Саша, девушка из Про Климат. Представься весело и радостно, спроси удобно ли говорить."
                else:
                    log.info(f"[{self.uuid[:8]}] Listening (VAD)...")
                    user_input = await self.listen_with_vad()
                    log.info(f"[{self.uuid[:8]}] Heard: '{user_input}'")

                    if not user_input or not user_input.strip():
                        if self.turn_count >= 4:
                            user_input = "Клиент молчит несколько раз. Тёпло и ласково попрощайся, пожелай отличного дня."
                            self.state = "ending"
                        else:
                            user_input = "Клиент молчит. Ласково переспроси, слышишь ли ты его, может быть проблемы со связью."

                # Start LLM + TTS in parallel with filler
                # Play filler immediately while generating
                filler_task = asyncio.create_task(self.play_filler())
                
                # Generate LLM response
                reply = await llm_chat(self.uuid, user_input, self.state)
                
                if not reply:
                    log.error(f"[{self.uuid[:8]}] LLM returned empty, ending call")
                    await self.stop_filler()
                    break

                # TTS
                wav_path = str(SOUNDS_DIR / f"t{self.turn_count}_{self.uuid[:8]}.wav")
                tts_ok = await yandex_tts(reply, wav_path)
                
                # Stop filler and play real response
                await self.stop_filler()
                
                if not tts_ok:
                    log.error(f"[{self.uuid[:8]}] TTS failed, ending call")
                    break

                log.info(f"[{self.uuid[:8]}] Playing response: {wav_path}")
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
    log.info("FreeSWITCH AI Sales Agent v3 (jane+good, VAD, fillers)")
    log.info(f"ESL: {ESL_HOST}:{ESL_PORT}")
    log.info(f"Voice: {TTS_VOICE} + {TTS_EMOTION}")
    log.info(f"LLM: {LLM_MODEL}")
    log.info("=" * 60)

    esl = ESLClient(ESL_HOST, ESL_PORT, ESL_PASSWORD)
    await esl.connect()
    await esl.subscribe_events()

    # Pre-generate filler phrases
    await pregenerate_fillers()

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
    await pregenerate_fillers()

    phone = TARGET_PHONE
    uuid = await originate_call(esl, phone)
    if uuid:
        log.info(f"[TEST] Call originated, UUID={uuid}")
        await asyncio.sleep(5)
        status = await esl.api(f"uuid_exists {uuid}")
        log.info(f"[TEST] Channel exists: {status}")

        handler = CallHandler(esl, uuid, caller_number=phone)
        active_calls[uuid] = handler
        await handler.run()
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




