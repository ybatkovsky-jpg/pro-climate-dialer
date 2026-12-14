#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy telephony route disabled; use middleware ESL or authorized v8 staging")

"""
FreeSWITCH AI Sales Agent — Про Климат
Uses FreeSWITCH ESL (Event Socket Library) + Yandex SpeechKit

Architecture:
  1. FreeSWITCH handles SIP/RTP (mod_sofia + Telphin trunk)
  2. Python agent connects via ESL (TCP :8021)
  3. Agent originates calls, plays TTS, records for STT
  4. Yandex SpeechKit for fast STT/TTS
  5. OpenRouter LLM for AI responses

Key FreeSWITCH commands:
  - uuid_broadcast: Play audio TO the caller
  - uuid_record: Record caller audio for STT
  - originate: Create outbound call via Sofia SIP profile
"""

import asyncio, json, os, sys, signal, logging, time, wave, struct, glob
import aiohttp
import socket
import threading

# --- Config ---
ESL_HOST = os.getenv("ESL_HOST", "127.0.0.1")
ESL_PORT = int(os.getenv("ESL_PORT", "8021"))
ESL_PASSWORD = os.getenv("ESL_PASSWORD", "")

# Yandex SpeechKit
YC_API_KEY = os.getenv("YC_API_KEY", "")
YC_FOLDER_ID = os.getenv("YC_FOLDER_ID", "")
TTS_VOICE = os.getenv("TTS_VOICE", "alena")
TTS_SPEED = float(os.getenv("TTS_SPEED", "1.1"))

# LLM
LLM_API_URL = os.getenv("LLM_API_URL", "https://openrouter.ai/api/v1/chat/completions")
LLM_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-4o-mini")

# Telphin SIP
SIP_PROFILE = os.getenv("SIP_PROFILE", "telphin")
CALLER_ID = os.getenv("CALLER_ID", "74212929876")

# Paths
SOUNDS_DIR = "/opt/freeswitch/sounds/custom"
RECORDINGS_DIR = "/opt/freeswitch/recordings"

# --- Logging ---
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[
        logging.FileHandler('/var/log/fs-ai-agent.log'),
        logging.StreamHandler()
    ]
)
log = logging.getLogger(__name__)

os.makedirs(SOUNDS_DIR, exist_ok=True)
os.makedirs(RECORDINGS_DIR, exist_ok=True)


# ============================================================
# ESL Client — simple TCP connection to FreeSWITCH
# ============================================================
class ESLClient:
    """Simple ESL client using raw TCP sockets."""
    
    def __init__(self, host, port, password):
        self.host = host
        self.port = port
        self.password = password
        self.sock = None
        self._lock = asyncio.Lock()
    
    async def connect(self):
        """Connect and authenticate to FreeSWITCH ESL."""
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.connect((self.host, self.port))
        self.sock.settimeout(10)
        
        # Read auth request
        resp = self._recv_response()
        if "auth/request" not in resp:
            raise Exception(f"No auth request: {resp[:100]}")
        
        # Send auth
        self._send_cmd(f"auth {self.password}\n\n")
        resp = self._recv_response()
        if "+OK" not in resp:
            raise Exception(f"Auth failed: {resp[:100]}")
        
        log.info("Connected to FreeSWITCH ESL")
    
    def _send_cmd(self, cmd):
        self.sock.sendall(cmd.encode())
    
    def _recv_response(self):
        """Read one ESL response (ends with double newline)."""
        data = b""
        while True:
            try:
                chunk = self.sock.recv(4096)
                if not chunk:
                    break
                data += chunk
                if b"\n\n" in data:
                    break
            except socket.timeout:
                break
        return data.decode('utf-8', errors='replace')
    
    async def api(self, cmd):
        """Send API command and get response."""
        async with self._lock:
            self._send_cmd(f"api {cmd}\n\n")
            resp = self._recv_response()
            parts = resp.split("\n\n", 1)
            if len(parts) > 1:
                return parts[1].strip()
            for line in resp.split("\n"):
                if line.strip() and not line.startswith("Content-Type") and not line.startswith("Content-Length") and not line.startswith("-"):
                    return line.strip()
            return resp
    
    async def bgapi(self, cmd):
        """Send background API command."""
        async with self._lock:
            self._send_cmd(f"bgapi {cmd}\n\n")
            resp = self._recv_response()
            return resp
    
    async def subscribe_events(self):
        """Subscribe to relevant events."""
        async with self._lock:
            self._send_cmd("event plain CHANNEL_CREATE CHANNEL_ANSWER CHANNEL_HANGUP CHANNEL_DESTROY DTMF CUSTOM\n\n")
            resp = self._recv_response()
            log.info(f"Subscribed to events")
    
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
        "speed": TTS_SPEED,
        "folderId": YC_FOLDER_ID,
        "format": "lpcm",
        "sampleRateHertz": "8000",
    }
    
    start = time.time()
    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, data=data, timeout=aiohttp.ClientTimeout(total=10)) as resp:
            if resp.status != 200:
                error = await resp.text()
                log.error(f"[TTS] Yandex TTS error {resp.status}: {error[:200]}")
                return False
            pcm_data = await resp.read()
    
    elapsed = time.time() - start
    
    with wave.open(output_path, 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(pcm_data)
    
    log.info(f"[TTS-Yandex] Synthesized in {elapsed:.2f}s, {len(pcm_data)} bytes -> {output_path}")
    return True


# ============================================================
# Yandex STT (file-based)
# ============================================================
async def yandex_stt_file(audio_path):
    """File-based STT via Yandex SpeechKit."""
    url = "https://stt.api.cloud.yandex.net/speech/v1/stt:recognize"
    headers = {"Authorization": f"Api-Key {YC_API_KEY}"}
    
    with wave.open(audio_path, 'rb') as wf:
        pcm_data = wf.readframes(wf.getnframes())
    
    params = {"lang": "ru-RU", "folderId": YC_FOLDER_ID, "format": "lpcm", "sampleRateHertz": "8000"}
    
    start = time.time()
    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, params=params, data=pcm_data,
                                timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                error = await resp.text()
                log.error(f"[STT-Yandex-File] Error {resp.status}: {error[:200]}")
                return ""
            result = await resp.json()
    
    text = result.get("result", "")
    elapsed = time.time() - start
    log.info(f"[STT-Yandex-File] {elapsed:.2f}s: '{text}'")
    return text


# ============================================================
# Yandex STT (streaming gRPC)
# ============================================================
async def yandex_stt_streaming(audio_path, timeout=30, max_silence=5):
    """Streaming transcription via Yandex SpeechKit STT gRPC."""
    try:
        import warnings
        warnings.filterwarnings("ignore", category=DeprecationWarning)
        import audioop
        import grpc
        import yandex.cloud.ai.stt.v2.stt_service_pb2 as stt_pb2
        import yandex.cloud.ai.stt.v2.stt_service_pb2_grpc as stt_pb2_grpc
    except ImportError as e:
        log.warning(f"[STT-Yandex] gRPC not available: {e}")
        return ""
    
    ssl_creds = grpc.ssl_channel_credentials()
    channel = grpc.secure_channel("stt.api.cloud.yandex.net:443", ssl_creds)
    stub = stt_pb2_grpc.SttServiceStub(channel)
    
    def request_iter():
        with wave.open(audio_path, 'rb') as wf:
            rate = wf.getframerate()
            config = stt_pb2.RecognitionConfig(
                specification=stt_pb2.RecognitionSpec(
                    language_code="ru-RU",
                    sample_rate_hertz=rate,
                    audio_encoding=stt_pb2.RecognitionSpec.LINEAR16_PCM,
                    partial_results=True,
                    max_silence_time_ms=int(max_silence * 1000),
                ),
                folder_id=YC_FOLDER_ID,
            )
            yield stt_pb2.StreamingRecognitionRequest(config=config)
            
            chunk_size = 3200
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
                    log.info(f"[STT-Yandex] FINAL: '{final_text}'")
                    return final_text
                else:
                    log.info(f"[STT-Yandex] Partial: '{text}'")
        
        return final_text
    except Exception as e:
        log.error(f"[STT-Yandex] Streaming error: {e}")
        return ""


# ============================================================
# LLM Chat
# ============================================================
SYSTEM_PROMPT = """Ты — Саша, менеджер компании «Про Климат».
Ты звонишь клиентам чтобы предложить услуги по установке и обслуживанию климатического оборудования:
кондиционеры, вентиляция, отопление, увлажнители.

Правила:
- Говори коротко, 1-2 предложения за раз
- Будь дружелюбным и ненавязчивым
- Если клиент не заинтересован — вежливо заверши звонок
- Если заинтересован — спроси когда удобно подъехать на замер"""

chat_histories = {}

async def llm_chat(call_id, user_input, state="greeting"):
    """Get AI response from LLM."""
    if call_id not in chat_histories:
        chat_histories[call_id] = [{"role": "system", "content": SYSTEM_PROMPT}]
    
    chat_histories[call_id].append({"role": "user", "content": user_input})
    
    start = time.time()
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
    elapsed = time.time() - start
    log.info(f"[LLM] {elapsed:.2f}s — State: {state}, Reply: {reply}")
    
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
        self.max_turns = 8
        self.active = True
        self.current_state = "greeting"
        self.rec_path = ""
    
    async def play_audio(self, wav_path):
        """Play audio file to the caller using uuid_broadcast."""
        result = await self.esl.api(f"uuid_broadcast {self.uuid} {wav_path}")
        log.info(f"[{self.uuid[:8]}] uuid_broadcast: {result[:200]}")
        return result

    async def start_recording(self):
        """Start recording the call for STT."""
        self.rec_path = f"{RECORDINGS_DIR}/stt_{self.uuid}_{int(time.time())}.wav"
        result = await self.esl.api(f"uuid_record {self.uuid} start {self.rec_path}")
        log.info(f"[{self.uuid[:8]}] Recording started")
    
    async def stop_recording(self):
        """Stop recording."""
        if self.rec_path:
            result = await self.esl.api(f"uuid_record {self.uuid} stop {self.rec_path}")
            log.info(f"[{self.uuid[:8]}] Recording stopped")
    
    async def listen(self, max_duration=15, silence_timeout=5):
        """Listen to caller: record, then transcribe."""
        await self.start_recording()
        await asyncio.sleep(max_duration)
        await self.stop_recording()
        await asyncio.sleep(0.5)
        
        if not os.path.exists(self.rec_path):
            log.warning(f"[{self.uuid[:8]}] Recording file not found: {self.rec_path}")
            return ""
        
        text = await yandex_stt_streaming(self.rec_path, timeout=max_duration, max_silence=silence_timeout)
        if not text:
            text = await yandex_stt_file(self.rec_path)
        
        return text
    
    async def run(self):
        """Main call loop."""
        log.info(f"[{self.uuid[:8]}] Call handler started, caller={self.caller_number}")
        
        try:
            while self.turn_count < self.max_turns and self.active:
                self.turn_count += 1
                turn_start = time.time()
                log.info(f"[{self.uuid[:8]}] === Turn {self.turn_count}, state={self.current_state} ===")
                
                if self.current_state == "greeting":
                    user_input = f"Начни звонок. Сценарий: warm-call. Номер клиента: {self.caller_number}. State: greeting"
                else:
                    log.info(f"[{self.uuid[:8]}] Listening to caller...")
                    listen_start = time.time()
                    user_input = await self.listen(max_duration=15, silence_timeout=5)
                    listen_elapsed = time.time() - listen_start
                    log.info(f"[{self.uuid[:8]}] Listen {listen_elapsed:.1f}s, heard: '{user_input}'")
                    
                    if not user_input or not user_input.strip():
                        if self.turn_count >= 3:
                            user_input = "Клиент молчит. Вежливо заверши звонок."
                            self.current_state = "ending"
                        else:
                            user_input = "Клиент молчит. Спроси снова."
                
                reply = await llm_chat(self.uuid, user_input, self.current_state)
                
                wav_path = f"{SOUNDS_DIR}/t{self.turn_count}_{self.uuid[:8]}.wav"
                tts_ok = await yandex_tts(reply, wav_path)
                if not tts_ok:
                    log.error(f"[{self.uuid[:8]}] TTS failed, ending call")
                    break
                
                log.info(f"[{self.uuid[:8]}] Playing audio: {wav_path}")
                await self.play_audio(wav_path)
                
                with wave.open(wav_path, 'rb') as wf:
                    duration = wf.getnframes() / wf.getframerate()
                log.info(f"[{self.uuid[:8]}] Playing {duration:.1f}s")
                await asyncio.sleep(duration + 0.5)
                
                turn_elapsed = time.time() - turn_start
                log.info(f"[{self.uuid[:8]}] Turn {self.turn_count} completed in {turn_elapsed:.1f}s")
                
                if self.current_state == "greeting":
                    self.current_state = "awaiting_response"
                elif any(w in reply.lower() for w in ["заверш", "позвон", "до свидан", "всего доброго"]):
                    self.current_state = "ending"
                    break
        
        except Exception as e:
            log.error(f"[{self.uuid[:8]}] Call handler error: {e}")
        finally:
            log.info(f"[{self.uuid[:8]}] Call ended, {self.turn_count} turns")
            chat_histories.pop(self.uuid, None)
    
    def mark_ended(self):
        self.active = False


# ============================================================
# Main Agent
# ============================================================
active_calls = {}

async def originate_call(esl, phone_number, caller_id=CALLER_ID):
    """Originate an outbound call via FreeSWITCH Sofia SIP profile."""
    cmd = (f"originate "
           f"{{origination_caller_id_number={caller_id},"
           f"origination_caller_id_name=ProKlimat}}"
           f"sofia/{SIP_PROFILE}/{phone_number} "
           f"&playback(silence_stream://2000)")
    
    log.info(f"Originating call to {phone_number}...")
    result = await esl.bgapi(cmd)
    log.info(f"Originate result: {result[:300]}")
    
    for line in result.split("\n"):
        if "+OK" in line:
            parts = line.split()
            for p in parts:
                if "-" in p and len(p) > 30:
                    return p.strip()
    return ""


async def main():
    log.info("Starting FreeSWITCH AI Sales Agent...")
    log.info(f"STT: yandex-streaming, TTS: yandex")
    log.info(f"YC API Key: {YC_API_KEY[:8]}...")
    log.info(f"YC Folder ID: {YC_FOLDER_ID}")
    
    esl = ESLClient(ESL_HOST, ESL_PORT, ESL_PASSWORD)
    await esl.connect()
    await esl.subscribe_events()
    
    log.info("Agent ready. Waiting for calls...")
    
    while True:
        try:
            data = b""
            try:
                esl.sock.settimeout(1)
                while True:
                    chunk = esl.sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                    if b"\n\n" in data:
                        break
            except socket.timeout:
                await asyncio.sleep(0.1)
                continue
            except ConnectionResetError:
                log.error("ESL connection lost, reconnecting...")
                await asyncio.sleep(5)
                await esl.connect()
                await esl.subscribe_events()
                continue
            
            if not data:
                continue
            
            event_text = data.decode('utf-8', errors='replace')
            headers = {}
            for line in event_text.split("\n"):
                if ": " in line:
                    key, val = line.split(": ", 1)
                    headers[key.strip()] = val.strip()
                elif line.strip() == "":
                    break
            
            event_name = headers.get("Event-Name", "")
            uuid = headers.get("Unique-ID", "")
            
            if not event_name or not uuid:
                continue
            
            if event_name == "CHANNEL_ANSWER":
                caller = headers.get("Caller-Caller-ID-Number", "")
                direction = headers.get("Call-Direction", "")
                log.info(f"📞 Channel answered: {uuid[:8]} caller={caller} dir={direction}")
                
                if uuid not in active_calls:
                    handler = CallHandler(esl, uuid, caller_number=caller)
                    active_calls[uuid] = handler
                    asyncio.create_task(handler.run())
            
            elif event_name in ("CHANNEL_HANGUP", "CHANNEL_DESTROY"):
                log.info(f"📞 Channel ended: {uuid[:8]}")
                handler = active_calls.pop(uuid, None)
                if handler:
                    handler.mark_ended()
        
        except Exception as e:
            log.error(f"Event loop error: {e}")
            await asyncio.sleep(1)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Agent stopped by user")
