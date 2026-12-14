#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy Asterisk/ARI/AMI route disabled; use middleware ESL")

"""ARI AI Sales Agent v5.0 — Про Климат (FIXED)
Yandex SpeechKit STT (streaming gRPC) + TTS (HTTP API)

Key fix: streaming STT now correctly reads gRPC results via
a shared list (thread-safe) instead of queue polling.
"""

import asyncio, json, subprocess, tempfile, os, sys, signal, logging, time, wave, struct, glob, threading
import aiohttp
import websockets
from pathlib import Path

# --- Config ---
ARI_HOST = "127.0.0.1"
ARI_PORT = 8088
ARI_USER = "ai-user"
ARI_PASS = ""
APP_NAME = "ai-sales-agent"

PIPER_BIN = "/opt/piper/piper/piper/piper"
PIPER_VOICE = "/opt/piper/voices/irina.onnx"
PIPER_LIB = "/opt/piper/piper/piper"

REMOTE_STT_URL = os.getenv("REMOTE_STT_URL", "http://64.188.56.25:5100/transcribe")

YC_API_KEY = os.getenv("YC_API_KEY", "")
YC_FOLDER_ID = os.getenv("YC_FOLDER_ID", "")
TTS_VOICE = os.getenv("TTS_VOICE", "alena")
TTS_SPEED = float(os.getenv("TTS_SPEED", "1.1"))

STT_MODE = os.getenv("STT_MODE", "yandex-streaming")
TTS_MODE = os.getenv("TTS_MODE", "yandex")

LLM_API_URL = os.getenv("LLM_API_URL", "https://openrouter.ai/api/v1/chat/completions")
LLM_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-4o-mini")

SOUNDS_DIR = "/var/lib/asterisk/sounds/custom"
TMP_DIR = "/tmp/ai-caller"
REC_DIR = "/var/spool/asterisk/monitor"

STT_TIMEOUT = int(os.getenv("STT_TIMEOUT", "12"))
STT_MAX_SILENCE = float(os.getenv("STT_MAX_SILENCE", "3.0"))
STT_SETTLE_SECS = float(os.getenv("STT_SETTLE_SECS", "0.6"))

os.makedirs(TMP_DIR, exist_ok=True)
os.makedirs(SOUNDS_DIR, exist_ok=True)
os.makedirs(REC_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)
log = logging.getLogger("ari-agent-v5")

active_calls = {}

if not YC_API_KEY or not YC_FOLDER_ID:
    if STT_MODE.startswith("yandex"):
        log.warning("YC_API_KEY/YC_FOLDER_ID not set, falling back to remote Whisper STT")
        STT_MODE = "remote"
    if TTS_MODE == "yandex":
        log.warning("YC_API_KEY/YC_FOLDER_ID not set, falling back to Piper TTS")
        TTS_MODE = "piper"

SYSTEM_PROMPT = """Ты — Саша, телефонный агент компании «Про Климат» (Хабаровск).
Компания: кондиционирование, вентиляция, отопление, тепловые насосы Aokol.
Сайт: climatepro.su, Телефон: 8(4212) 92-98-76, АОН: ПРО КЛИМАТ.

СТИЛЬ: коротко, до 12 слов. Без пафоса, живой язык. Не перебивай. Клиент говорит больше тебя.
ЗАПРЕЩЕНО: говорить что ты AI/робот, спорить, обещать несуществующее, переходить на «ты».

ПРАЙС:
- Обслуживание настенного 07/09: 3500₽
- Мульти-сплит: от 5000₽
- Диагностика: от 1500₽
- Заправка фреоном: от 2000₽
- Установка настенного «под ключ»: от 12000₽
- Тепловой насос Aokol под ключ: от 180000₽
- Оплата по расчётному счёту: +15%

СЦЕНАРИЙ: {scenario}
Доступные сценарии: warm-call, b2c, bought. Входящие звонки НЕ обрабатываются роботом — только исходящие.

ОТВЕТ В ФОРМАТЕ JSON:
{{"state": "<state>", "reply": "<слова клиенту>", "crm_action": "<для CRM>", "next_state": "<следующий state>", "hangup": false}}

Если нужно завершить: hangup=true"""


# ============================================================
# TTS
# ============================================================

def synthesize_piper(text, sound_name):
    tmp_wav = os.path.join(TMP_DIR, f"{sound_name}_raw.wav")
    out_wav = os.path.join(SOUNDS_DIR, f"{sound_name}.wav")
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = PIPER_LIB
    proc = subprocess.run(
        [PIPER_BIN, "--model", PIPER_VOICE, "--output_file", tmp_wav],
        input=text.encode('utf-8'), env=env, capture_output=True, timeout=30,
    )
    if proc.returncode != 0:
        log.error(f"Piper error: {proc.stderr.decode()}")
        return ""
    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1', '-acodec', 'pcm_s16le', out_wav], capture_output=True, timeout=15)
    stem = os.path.join(SOUNDS_DIR, sound_name)
    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1', '-f', 'mulaw', f'{stem}.ulaw'], capture_output=True, timeout=15)
    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1', '-f', 'alaw', f'{stem}.alaw'], capture_output=True, timeout=15)
    os.chmod(out_wav, 0o644)
    try:
        import pwd, grp
        os.chown(out_wav, pwd.getpwnam('asterisk').pw_uid, grp.getgrnam('asterisk').gr_gid)
    except: pass
    log.info(f"TTS (Piper): {out_wav}")
    return f"custom/{sound_name}"


def synthesize_yandex(text, sound_name):
    import requests as req
    out_wav = os.path.join(SOUNDS_DIR, f"{sound_name}.wav")
    tmp_raw = os.path.join(TMP_DIR, f"{sound_name}_yandex.pcm")
    try:
        headers = {"Authorization": f"Api-Key {YC_API_KEY}"}
        params = {
            "text": text, "lang": "ru-RU", "voice": TTS_VOICE, "speed": str(TTS_SPEED),
            "format": "lpcm", "sampleRateHertz": "16000", "folderId": YC_FOLDER_ID,
        }
        log.info(f"[TTS-Yandex] Synthesizing: '{text[:50]}...' (voice={TTS_VOICE})")
        t0 = time.time()
        resp = req.post("https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize", headers=headers, params=params, timeout=10)
        if resp.status_code != 200:
            log.error(f"[TTS-Yandex] Error: {resp.status_code} {resp.text[:300]}")
            return ""
        synth_time = time.time() - t0
        log.info(f"[TTS-Yandex] Synthesized in {synth_time:.2f}s, {len(resp.content)} bytes")
        with open(tmp_raw, "wb") as f:
            f.write(resp.content)
        subprocess.run(['ffmpeg', '-y', '-f', 's16le', '-ar', '16000', '-ac', '1', '-i', tmp_raw, '-ar', '8000', '-ac', '1', '-acodec', 'pcm_s16le', out_wav], capture_output=True, timeout=15)
        stem = os.path.join(SOUNDS_DIR, sound_name)
        subprocess.run(['ffmpeg', '-y', '-f', 's16le', '-ar', '16000', '-ac', '1', '-i', tmp_raw, '-ar', '8000', '-ac', '1', '-f', 'mulaw', f'{stem}.ulaw'], capture_output=True, timeout=15)
        subprocess.run(['ffmpeg', '-y', '-f', 's16le', '-ar', '16000', '-ac', '1', '-i', tmp_raw, '-ar', '8000', '-ac', '1', '-f', 'alaw', f'{stem}.alaw'], capture_output=True, timeout=15)
        os.chmod(out_wav, 0o644)
        for extra in [f'{stem}.ulaw', f'{stem}.alaw']:
            try: os.chmod(extra, 0o644)
            except: pass
        try:
            import pwd, grp
            os.chown(out_wav, pwd.getpwnam('asterisk').pw_uid, grp.getgrnam('asterisk').gr_gid)
        except: pass
        log.info(f"[TTS-Yandex] Saved: {out_wav} ({os.path.getsize(out_wav)} bytes)")
        return f"custom/{sound_name}"
    except Exception as e:
        log.error(f"[TTS-Yandex] Error: {e}")
        return ""
    finally:
        try: os.remove(tmp_raw)
        except: pass


def synthesize(text, sound_name):
    if TTS_MODE == "yandex":
        result = synthesize_yandex(text, sound_name)
        if result:
            return result
        log.warning("[TTS] Yandex TTS failed, falling back to Piper")
    return synthesize_piper(text, sound_name)


# ============================================================
# STT
# ============================================================

def asterisk_cli(cmd):
    result = subprocess.run(['asterisk', '-rx', cmd], capture_output=True, timeout=10)
    return result.stdout.decode('utf-8', errors='replace').strip()


class YandexStreamingSTT:
    """Yandex SpeechKit streaming STT via gRPC.
    Reads MixMonitor file in chunks, streams to Yandex, gets real-time results."""
    
    def __init__(self, channel_id, asterisk_channel_name="", peer_channel_name=""):
        self.channel_id = channel_id
        self.asterisk_channel_name = asterisk_channel_name
        self.peer_channel_name = peer_channel_name
        self._self_started_mixmonitor = False
    
    def _get_capture_channel(self):
        if self.peer_channel_name:
            return self.peer_channel_name
        output = asterisk_cli('core show channels concise')
        for line in output.split('\n'):
            if self.channel_id in line and line.strip():
                parts = line.split('!')
                if parts:
                    return parts[0].strip()
        return ""
    
    async def listen(self, timeout=STT_TIMEOUT, max_silence=STT_MAX_SILENCE) -> str:
        if not YC_API_KEY or not YC_FOLDER_ID:
            log.warning("[STT-Yandex] Not configured")
            return await self._fallback_listen(timeout, max_silence)
        
        rec_path = await self._start_capture()
        if not rec_path:
            return ""
        
        await asyncio.sleep(STT_SETTLE_SECS)
        
        try:
            text = await self._streaming_transcribe(rec_path, timeout, max_silence)
            if text:
                return text
            log.warning("[STT-Yandex] Streaming returned empty, trying file-based")
        except Exception as e:
            log.warning(f"[STT-Yandex] Streaming error: {e}, trying file-based")
        
        return await self._file_based_yandex(rec_path, timeout, max_silence)
    
    async def _start_capture(self):
        rec_patterns = [f"{REC_DIR}/telphin_*.wav", f"{REC_DIR}/novofon_*.wav"]
        candidates = sorted(sum([glob.glob(p) for p in rec_patterns], []), key=os.path.getmtime, reverse=True)
        for f in candidates[:5]:
            if time.time() - os.path.getmtime(f) < 120:
                log.info(f"[STT-Yandex] Using dialplan recording: {f}")
                return f
        
        capture_chan = self.peer_channel_name or self._get_capture_channel()
        if not capture_chan:
            log.error(f"[STT-Yandex] No capture channel")
            return ""
        
        rec_name = f"ystt_{self.channel_id[:8]}_{int(time.time())}"
        rec_path = f"{REC_DIR}/{rec_name}.wav"
        asterisk_cli(f'mixmonitor start {capture_chan} {rec_path} b')
        self._self_started_mixmonitor = True
        return rec_path
    
    async def _streaming_transcribe(self, rec_path, timeout, max_silence):
        """FIXED: Stream audio from MixMonitor file to Yandex gRPC STT.
        Uses shared list for thread-safe result collection."""
        import audioop
        import grpc
        import yandex.cloud.ai.stt.v2.stt_service_pb2 as stt_pb2
        import yandex.cloud.ai.stt.v2.stt_service_pb2_grpc as stt_pb2_grpc
        import queue
        
        ssl_creds = grpc.ssl_channel_credentials()
        channel = grpc.secure_channel("stt.api.cloud.yandex.net:443", ssl_creds)
        stub = stt_pb2_grpc.SttServiceStub(channel)
        
        # Shared state between threads
        audio_queue = queue.Queue()
        # Use a list instead of queue for results (simpler, thread-safe with GIL)
        results = []
        stream_error = [None]  # Use list for mutability in closure
        stream_done = threading.Event()
        
        def request_generator():
            # First message: config
            yield stt_pb2.StreamingRecognitionRequest(
                config=stt_pb2.RecognitionConfig(
                    specification=stt_pb2.RecognitionSpec(
                        language_code="ru-RU",
                        sample_rate_hertz=16000,
                        audio_encoding=stt_pb2.RecognitionSpec.LINEAR16_PCM,
                        partial_results=True,
                        single_utterance=False,
                        profanity_filter=False,
                        literature_text=True,
                    ),
                    folder_id=YC_FOLDER_ID,
                ),
            )
            # Then audio chunks
            while not stream_done.is_set():
                try:
                    chunk = audio_queue.get(timeout=0.1)
                    if chunk is None:
                        break
                    yield stt_pb2.StreamingRecognitionRequest(audio_content=chunk)
                except queue.Empty:
                    continue
        
        def grpc_reader():
            try:
                metadata = [("authorization", f"Api-Key {YC_API_KEY}")]
                responses = stub.StreamingRecognize(request_generator(), metadata=metadata)
                log.info("[STT-Yandex-Stream] gRPC stream connected, waiting for responses...")
                for response in responses:
                    for chunk in response.chunks:
                        text = chunk.alternatives[0].text if chunk.alternatives else ""
                        is_final = chunk.final
                        results.append((text, is_final))
                        if is_final:
                            log.info(f"[STT-Yandex-Stream] FINAL: '{text}'")
                        elif text:
                            log.info(f"[STT-Yandex-Stream] Partial: '{text}'")
            except grpc.RpcError as e:
                log.error(f"[STT-Yandex-Stream] gRPC error: {e.code()} - {e.details()}")
                stream_error[0] = str(e)
            except Exception as e:
                log.error(f"[STT-Yandex-Stream] Error: {e}")
                stream_error[0] = str(e)
        
        # Start gRPC reader thread
        reader_thread = threading.Thread(target=grpc_reader, daemon=True)
        reader_thread.start()
        
        # Wait a moment for gRPC connection to establish
        await asyncio.sleep(0.3)
        
        last_offset = 44  # Skip WAV header
        start_time = time.time()
        silence_start = None
        speech_detected = False
        last_final_text = ""
        last_result_count = 0
        
        try:
            while time.time() - start_time < timeout:
                await asyncio.sleep(0.15)
                
                # Check for new gRPC results
                if len(results) > last_result_count:
                    for text, is_final in results[last_result_count:]:
                        if is_final and text:
                            last_final_text = text
                        elif text and not speech_detected:
                            speech_detected = True
                            log.info("[STT-Yandex-Stream] Speech detected (got partial)")
                    last_result_count = len(results)
                    
                    # If we got a final result with text, we're done
                    if last_final_text:
                        # Wait a tiny bit more in case there's more
                        await asyncio.sleep(0.3)
                        # Check for any newer final results
                        for text, is_final in results[last_result_count:]:
                            if is_final and text:
                                last_final_text = text
                        log.info(f"[STT-Yandex-Stream] Got final result, done: '{last_final_text}'")
                        break
                
                # Check recording file for new audio
                if not os.path.exists(rec_path):
                    continue
                
                try:
                    current_size = os.path.getsize(rec_path)
                except:
                    continue
                
                if current_size <= last_offset:
                    # No new data - check for silence after speech
                    if speech_detected and silence_start is None:
                        # Only start silence timer if we've been getting results
                        if last_result_count > 0:
                            silence_start = time.time()
                    elif speech_detected and silence_start and time.time() - silence_start > max_silence:
                        log.info("[STT-Yandex-Stream] Silence after speech with results")
                        break
                    continue
                
                new_data_size = current_size - last_offset
                if new_data_size > 0:
                    try:
                        with open(rec_path, 'rb') as f:
                            f.seek(last_offset)
                            new_audio = f.read(new_data_size)
                        last_offset = current_size
                    except:
                        continue
                    
                    if new_audio and len(new_audio) > 100:
                        raw = new_audio
                        if last_offset <= 44 + len(new_audio) and raw[:4] == b'RIFF':
                            raw = raw[44:]
                        
                        try:
                            resampled, _ = audioop.ratecv(raw, 2, 1, 8000, 16000, None)
                            if resampled:
                                audio_queue.put(resampled)
                                if not speech_detected:
                                    # Mark speech detected based on audio size
                                    if new_data_size > 3000:
                                        speech_detected = True
                                        log.info("[STT-Yandex-Stream] Speech detected (audio volume)")
                                silence_start = None  # Reset silence on new audio
                        except Exception as e:
                            log.warning(f"[STT-Yandex-Stream] Resample error: {e}")
            
            # Signal end of audio
            audio_queue.put(None)
            stream_done.set()
            
            # Wait for final results from gRPC
            await asyncio.sleep(1.0)
            
            # Check for any final results that came in late
            for text, is_final in results:
                if is_final and text:
                    last_final_text = text
        
        finally:
            stream_done.set()
            audio_queue.put(None)
            channel.close()
        
        # Stop MixMonitor if we started it
        if self._self_started_mixmonitor:
            capture_chan = self.peer_channel_name or self._get_capture_channel()
            if capture_chan:
                asterisk_cli(f'mixmonitor stop {capture_chan}')
        
        if stream_error[0] and not last_final_text:
            log.error(f"[STT-Yandex-Stream] Stream had errors: {stream_error[0]}")
        
        return last_final_text
    
    async def _file_based_yandex(self, rec_path, timeout, max_silence):
        """Fallback: wait for recording, send whole file to Yandex sync API"""
        import requests as req
        
        initial_size = 0
        if os.path.exists(rec_path):
            initial_size = os.path.getsize(rec_path)
        
        start_time = time.time()
        last_size = initial_size
        silence_start = None
        speech_detected = False
        
        while time.time() - start_time < timeout:
            await asyncio.sleep(0.5)
            if not os.path.exists(rec_path):
                continue
            current_size = os.path.getsize(rec_path)
            new_bytes = current_size - initial_size
            if new_bytes > 2000:
                if not speech_detected:
                    speech_detected = True
                if current_size > last_size + 500:
                    silence_start = None
                    last_size = current_size
                else:
                    if silence_start is None:
                        silence_start = time.time()
                    elif time.time() - silence_start > max_silence:
                        break
        
        if self._self_started_mixmonitor:
            capture_chan = self.peer_channel_name or self._get_capture_channel()
            if capture_chan:
                asterisk_cli(f'mixmonitor stop {capture_chan}')
        
        await asyncio.sleep(0.5)
        
        if not os.path.exists(rec_path) or os.path.getsize(rec_path) < 1000:
            return ""
        
        raw_path = rec_path.replace(".wav", "_16k.pcm")
        subprocess.run(
            ["ffmpeg", "-y", "-i", rec_path, "-ar", "16000", "-ac", "1",
             "-f", "s16le", "-acodec", "pcm_s16le", raw_path],
            capture_output=True, timeout=15
        )
        if not os.path.exists(raw_path):
            return ""
        
        try:
            with open(raw_path, "rb") as f:
                audio_data = f.read()
            t0 = time.time()
            headers = {"Authorization": f"Api-Key {YC_API_KEY}"}
            params = {"lang": "ru-RU", "folderId": YC_FOLDER_ID, "format": "lpcm", "sampleRateHertz": "16000"}
            resp = req.post("https://stt.api.cloud.yandex.net/speech/v1/stt:recognize",
                          headers=headers, params=params, data=audio_data, timeout=30)
            stt_time = time.time() - t0
            if resp.status_code == 200:
                text = resp.json().get("result", "").strip()
                log.info(f"[STT-Yandex-File] Result in {stt_time:.2f}s: '{text}'")
                return text
            else:
                log.error(f"[STT-Yandex-File] Error: {resp.status_code} {resp.text[:300]}")
                return ""
        except Exception as e:
            log.error(f"[STT-Yandex-File] Error: {e}")
            return ""
        finally:
            try: os.remove(raw_path)
            except: pass
    
    async def _fallback_listen(self, timeout, max_silence):
        """Fallback to remote Whisper STT"""
        log.info("[STT] Using remote Whisper fallback")
        rec_path = await self._start_capture()
        if not rec_path:
            return ""
        await asyncio.sleep(STT_SETTLE_SECS)
        initial_size = 0
        if os.path.exists(rec_path):
            initial_size = os.path.getsize(rec_path)
        start_time = time.time()
        last_size = initial_size
        silence_start = None
        speech_detected = False
        while time.time() - start_time < timeout:
            await asyncio.sleep(0.5)
            if not os.path.exists(rec_path):
                continue
            current_size = os.path.getsize(rec_path)
            new_bytes = current_size - initial_size
            if new_bytes > 2000:
                if not speech_detected:
                    speech_detected = True
                if current_size > last_size + 500:
                    silence_start = None
                    last_size = current_size
                else:
                    if silence_start is None:
                        silence_start = time.time()
                    elif time.time() - silence_start > max_silence:
                        break
        if self._self_started_mixmonitor:
            capture_chan = self.peer_channel_name or self._get_capture_channel()
            if capture_chan:
                asterisk_cli(f'mixmonitor stop {capture_chan}')
        await asyncio.sleep(0.5)
        if not os.path.exists(rec_path) or os.path.getsize(rec_path) < 1000:
            return ""
        conv_path = rec_path.replace(".wav", "_16k.wav")
        subprocess.run(["ffmpeg", "-y", "-i", rec_path, "-ar", "16000", "-ac", "1", "-acodec", "pcm_s16le", conv_path], capture_output=True, timeout=15)
        if not os.path.exists(conv_path):
            return ""
        try:
            import requests as req
            with open(conv_path, "rb") as f:
                files = {"file": (os.path.basename(conv_path), f, "audio/wav")}
                resp = req.post(REMOTE_STT_URL, files=files, data={"language": "ru"}, timeout=30)
            if resp.status_code == 200:
                text = resp.json().get("text", "").strip()
                log.info(f"[STT-Whisper] Result: '{text}'")
                return text
            return ""
        except Exception as e:
            log.error(f"[STT-Whisper] Error: {e}")
            return ""
        finally:
            try: os.remove(conv_path)
            except: pass


def get_wav_duration(path):
    try:
        with wave.open(path, 'r') as w:
            return w.getnframes() / float(w.getframerate())
    except:
        return 5.0


def get_media_duration(media):
    name = media.replace('sound:', '')
    if name.startswith('custom/'):
        stem = name.split('/', 1)[1]
        candidates = [
            os.path.join(SOUNDS_DIR, f'{stem}.wav'),
            os.path.join(SOUNDS_DIR, f'{stem}.gsm'),
            os.path.join(SOUNDS_DIR, f'{stem}.ulaw'),
            os.path.join(SOUNDS_DIR, f'{stem}.alaw'),
            os.path.join(SOUNDS_DIR, f'{stem}.WAV'),
        ]
        for path in candidates:
            if os.path.exists(path):
                try:
                    probe = subprocess.run(
                        ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'default=noprint_wrappers=1:nokey=1', path],
                        capture_output=True, text=True, timeout=5
                    )
                    val = (probe.stdout or '').strip()
                    if val:
                        return float(val)
                except:
                    pass
                if path.lower().endswith('.wav'):
                    return get_wav_duration(path)
    return 5.0


# ============================================================
# LLM
# ============================================================
def ask_llm(user_text, history, scenario="warm-call"):
    import requests as req
    system = SYSTEM_PROMPT.format(scenario=scenario)
    messages = [{"role": "system", "content": system}]
    for h in history[-12:]:
        messages.append(h)
    messages.append({"role": "user", "content": user_text})
    headers = {"Authorization": f"Bearer {LLM_API_KEY}", "Content-Type": "application/json"}
    payload = {"model": LLM_MODEL, "messages": messages, "temperature": 0.7, "max_tokens": 300}
    try:
        t0 = time.time()
        resp = req.post(LLM_API_URL, json=payload, headers=headers, timeout=15)
        llm_time = time.time() - t0
        if resp.status_code == 200:
            content = resp.json()["choices"][0]["message"]["content"]
            try:
                if "```" in content:
                    content = content.split("```")[1]
                    if content.startswith("json"):
                        content = content[4:]
                result = json.loads(content.strip())
                reply = result.get("reply", "")
                state = result.get("state", result.get("next_state", scenario))
                next_state = result.get("next_state", state)
                hangup = result.get("hangup", False)
                crm_action = result.get("crm_action", "")
                log.info(f"[LLM] {llm_time:.2f}s — State: {state}, Reply: {reply}")
                return {"reply": reply, "state": state, "next_state": next_state, "hangup": hangup, "crm_action": crm_action}
            except json.JSONDecodeError:
                log.warning(f"[LLM] Non-JSON: {content[:200]}")
                return {"reply": content.strip()[:200], "state": scenario, "next_state": scenario, "hangup": False, "crm_action": ""}
        else:
            log.error(f"[LLM] API error: {resp.status_code}")
            return {"reply": "Извините, перезвоните позже.", "state": "error", "next_state": "error", "hangup": True, "crm_action": ""}
    except Exception as e:
        log.error(f"[LLM] Exception: {e}")
        return {"reply": "", "state": "error", "next_state": "error", "hangup": True, "crm_action": ""}


# ============================================================
# ARI Client
# ============================================================
class ARIClient:
    def __init__(self):
        self.base_url = f"http://{ARI_HOST}:{ARI_PORT}"
        self.auth = aiohttp.BasicAuth(ARI_USER, ARI_PASS)
        self.session = None
        self.ws = None
    async def connect(self):
        self.session = aiohttp.ClientSession()
        ws_url = f"ws://{ARI_HOST}:{ARI_PORT}/ari/events?app={APP_NAME}&api_key={ARI_USER}:{ARI_PASS}"
        self.ws = await self.session.ws_connect(ws_url)
        log.info("Connected to ARI WebSocket")
    async def close(self):
        if self.ws: await self.ws.close()
        if self.session: await self.session.close()

    async def create_bridge(self, bridge_type="mixing", bridge_id=None, name=None):
        """Create a new bridge"""
        params = {"type": bridge_type}
        if bridge_id:
            params["bridgeId"] = bridge_id
        if name:
            params["name"] = name
        url = f"{self.base_url}/ari/bridges"
        async with self.session.post(url, auth=self.auth, params=params) as resp:
            text = await resp.text()
            return resp.status, text

    async def add_channel_to_bridge(self, bridge_id, channel_id, role=None):
        """Add a channel to a bridge"""
        params = {}
        if role:
            params["role"] = role
        url = f"{self.base_url}/ari/bridges/{bridge_id}/addChannel"
        async with self.session.post(url, auth=self.auth, params={**params, "channel": channel_id}) as resp:
            text = await resp.text()
            return resp.status, text
    async def api_post(self, path, **kwargs):
        url = f"{self.base_url}/ari{path}"
        async with self.session.post(url, auth=self.auth, **kwargs) as resp:
            text = await resp.text()
            return resp.status, text
    async def api_delete(self, path, **kwargs):
        url = f"{self.base_url}/ari{path}"
        async with self.session.delete(url, auth=self.auth, **kwargs) as resp:
            text = await resp.text()
            return resp.status, text
    async def api_get(self, path, **kwargs):
        url = f"{self.base_url}/ari{path}"
        async with self.session.get(url, auth=self.auth, **kwargs) as resp:
            text = await resp.text()
            return resp.status, text

    async def redirect_channel(self, channel_id, context, extension, priority="1"):
        """Redirect a channel to a different dialplan context"""
        url = f"{self.base_url}/ari/channels/{channel_id}/redirect"
        async with self.session.post(url, auth=self.auth,
                                     json={"context": context, "extension": extension, "priority": priority}) as resp:
            text = await resp.text()
            return resp.status, text

    async def set_channel_var(self, channel_id, variable, value):
        """Set a channel variable"""
        url = f"{self.base_url}/ari/channels/{channel_id}/variable"
        async with self.session.post(url, auth=self.auth,
                                     json={"variable": variable, "value": value}) as resp:
            text = await resp.text()
            return resp.status, text
    async def play_sound(self, channel_id, media, lang=None):
        params = {"media": f"sound:{media}"}
        if lang: params["lang"] = lang
        return await self.api_post(f"/channels/{channel_id}/play", params=params)
    async def play_bridge_sound(self, bridge_id, media, lang=None):
        params = {"media": f"sound:{media}"}
        if lang: params["lang"] = lang
        return await self.api_post(f"/bridges/{bridge_id}/play", params=params)
    async def get_channel_var(self, channel_id, variable):
        status, text = await self.api_get(f"/channels/{channel_id}/variable", params={"variable": variable})
        if status == 200:
            try: return json.loads(text).get("value", "")
            except: return ""
        return ""
    async def list_channels(self):
        status, text = await self.api_get("/channels")
        if status == 200:
            try: return json.loads(text)
            except: return []
        return []
    async def list_bridges(self):
        status, text = await self.api_get("/bridges")
        if status == 200:
            try: return json.loads(text)
            except: return []
        return []
    async def hangup_channel(self, channel_id):
        return await self.api_delete(f"/channels/{channel_id}")
    async def get_channel_info(self, channel_id):
        status, text = await self.api_get(f"/channels/{channel_id}")
        if status == 200:
            return json.loads(text)
        return None
    async def wait_for_channel_state(self, channel_id, target_state="Up", timeout=40, poll_interval=0.5):
        deadline = time.time() + timeout
        last_state = None
        while time.time() < deadline:
            info = await self.get_channel_info(channel_id)
            if info:
                last_state = info.get("state")
                if last_state == target_state:
                    return info
            await asyncio.sleep(poll_interval)
        return {"state": last_state} if last_state else None
    async def listen_events(self):
        async for msg in self.ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                yield json.loads(msg.data)
            elif msg.type == aiohttp.WSMsgType.ERROR:
                log.error(f"WebSocket error: {self.ws.exception()}")
                break


# ============================================================
# Call Handler
# ============================================================
class CallHandler:
    def __init__(self, client, channel_id, scenario="warm-call", caller_number="", greeting_mode="ari"):
        self.client = client
        self.channel_id = channel_id
        self.scenario = scenario
        self.caller_number = caller_number
        self.greeting_mode = greeting_mode
        self.history = []
        self.current_state = "awaiting_response" if greeting_mode == "dialplan-greeting" else "greeting"
        self.turn_count = 0
        self.max_turns = 15
        self.stt = None
        self.asterisk_channel_name = ""
        self.active = True
        self.bridge_id = ""
        self.linkedid = ""
        self.peer_channel_id = ""
        self.peer_channel_name = ""
        self.pjsip_channel_name = ""

    def mark_ended(self):
        self.active = False

    async def _refresh_media_target(self):
        try:
            channels = await self.client.list_channels()
            bridges = await self.client.list_bridges()
            own = None
            for ch in channels:
                if ch.get("id") == self.channel_id:
                    own = ch
                    break
            if own:
                self.linkedid = own.get("dialplan", {}).get("linkedid") or own.get("connected", {}).get("id") or self.linkedid
                if not self.linkedid:
                    self.linkedid = await self.client.get_channel_var(self.channel_id, "CHANNEL(linkedid)")
            if not self.linkedid:
                self.linkedid = await self.client.get_channel_var(self.channel_id, "CHANNEL(linkedid)")
            candidates = []
            for ch in channels:
                cid = ch.get("id", "")
                name = ch.get("name", "")
                if cid == self.channel_id:
                    continue
                linked = await self.client.get_channel_var(cid, "CHANNEL(linkedid)")
                if self.linkedid and linked != self.linkedid:
                    continue
                if name.startswith('PJSIP/'):
                    candidates.append((0, ch))
                elif name.endswith(';2'):
                    candidates.append((1, ch))
            candidates.sort(key=lambda x: x[0])
            chosen = candidates[0][1] if candidates else None
            if chosen:
                self.peer_channel_id = chosen.get("id", "")
                self.peer_channel_name = chosen.get("name", "")
                if chosen.get("name", "").startswith("PJSIP/"):
                    self.pjsip_channel_name = chosen.get("name", "")
            else:
                self.peer_channel_id = ""
                self.peer_channel_name = ""
                self.pjsip_channel_name = ""
            self.bridge_id = ""
            if self.peer_channel_id:
                for br in bridges:
                    if self.peer_channel_id in br.get("channels", []):
                        self.bridge_id = br.get("id", "")
                        break
            log.info(f"[{self.channel_id[:8]}] Media: linkedid={self.linkedid} peer={self.peer_channel_name} bridge={self.bridge_id}")
            
            # Redirect PJSIP channel into Stasis so ARI can play audio on it
            if self.peer_channel_id and not getattr(self, '_peer_in_stasis', False):
                try:
                    status, resp = await self.client.redirect_channel(
                        self.peer_channel_id, "stasis-bridge", "s", "1"
                    )
                    if status == 200:
                        self._peer_in_stasis = True
                        log.info(f"[{self.channel_id[:8]}] PJSIP redirected to Stasis: {status}")
                    else:
                        log.warning(f"[{self.channel_id[:8]}] PJSIP redirect failed: {status} {resp[:200]}")
                except Exception as e:
                    log.warning(f"[{self.channel_id[:8]}] PJSIP redirect error: {e}")
        except Exception as e:
            log.warning(f"[{self.channel_id[:8]}] Media refresh failed: {e}")

    async def run(self):
        try:
            log.info(f"[{self.channel_id[:8]}] Call started, scenario={self.scenario}, stt={STT_MODE}, tts={TTS_MODE}")
            ch_info = await self.client.get_channel_info(self.channel_id)
            initial_state = ch_info.get("state") if ch_info else "unknown"
            if initial_state != "Up":
                ch_info = await self.client.wait_for_channel_state(self.channel_id, target_state="Up", timeout=40)
                answered_state = ch_info.get("state") if ch_info else "unknown"
                if answered_state != "Up":
                    log.warning(f"[{self.channel_id[:8]}] Not answered")
                    await self.client.hangup_channel(self.channel_id)
                    return
            ch_info = await self.client.get_channel_info(self.channel_id)
            if ch_info:
                self.asterisk_channel_name = ch_info.get("name", "")
                log.info(f"[{self.channel_id[:8]}] Channel: {self.asterisk_channel_name}")
            self.linkedid = await self.client.get_channel_var(self.channel_id, "CHANNEL(linkedid)")
            await self._refresh_media_target()
            
            # For PJSIP direct mode: create a mixing bridge and add the channel
            # This is needed because Stasis channels don't have an audio path by default
            is_pjsip = self.asterisk_channel_name.startswith("PJSIP/")
            if is_pjsip and not self.bridge_id:
                log.info(f"[{self.channel_id[:8]}] Creating mixing bridge for PJSIP channel...")
                status, resp = await self.client.create_bridge("mixing")
                if status == 200:
                    bridge_data = json.loads(resp)
                    self.bridge_id = bridge_data.get("id", "")
                    log.info(f"[{self.channel_id[:8]}] Bridge created: {self.bridge_id}")
                    self._own_bridge = True  # Mark that we created this bridge
                    
                    # Add channel to bridge
                    add_status, add_resp = await self.client.add_channel_to_bridge(self.bridge_id, self.channel_id)
                    log.info(f"[{self.channel_id[:8]}] Add to bridge: status={add_status}")
                else:
                    log.error(f"[{self.channel_id[:8]}] Bridge creation failed: {status} {resp[:200]}")
            self.stt = YandexStreamingSTT(self.channel_id, self.asterisk_channel_name, self.pjsip_channel_name or self.peer_channel_name)
            while self.turn_count < self.max_turns:
                if not self.active:
                    break
                self.turn_count += 1
                turn_start = time.time()
                log.info(f"[{self.channel_id[:8]}] === Turn {self.turn_count}, state={self.current_state} ===")
                if self.turn_count == 1 and self.greeting_mode != "dialplan-greeting":
                    user_input = f"Начни звонок. Сценарий: {self.scenario}. Номер клиента: {self.caller_number}. State: greeting"
                else:
                    log.info(f"[{self.channel_id[:8]}] Listening to caller...")
                    listen_start = time.time()
                    user_input = await self._listen()
                    listen_time = time.time() - listen_start
                    log.info(f"[{self.channel_id[:8]}] Listen took {listen_time:.1f}s, heard: '{user_input}'")
                    if not self.active:
                        break
                    if not user_input.strip():
                        user_input = "[клиент молчит]"
                llm_result = ask_llm(user_input, self.history, self.scenario)
                reply_text = llm_result.get("reply", "")
                self.current_state = llm_result.get("next_state", llm_result.get("state", self.current_state))
                self.history.append({"role": "user", "content": user_input})
                self.history.append({"role": "assistant", "content": json.dumps(llm_result, ensure_ascii=False)})
                if reply_text and self.active:
                    tts_start = time.time()
                    sound_name = f"t{self.turn_count}_{self.channel_id[:8]}"
                    media = synthesize(reply_text, sound_name)
                    tts_time = time.time() - tts_start
                    log.info(f"[{self.channel_id[:8]}] TTS took {tts_time:.1f}s, media={media}")
                    if media:
                        ch_info = await self.client.get_channel_info(self.channel_id)
                        if not ch_info or ch_info.get('state') == 'Destroyed':
                            self.active = False
                            break
                        # Play audio to the caller via DIALPLAN (not ARI!)
                        # ARI Playback doesn't work on Stasis channels - audio doesn't reach RTP
                        # Instead: redirect PJSIP channel to dialplan [ai-play] which does Playback()
                        played = False
                        
                        # For dialplan-greeting mode: PJSIP is in Stasis, redirect it
                        if self.greeting_mode == "dialplan-greeting" and self.peer_channel_id:
                            # Set the PLAY_FILE variable, then redirect to ai-play context
                            sound_path = media.replace("custom/", "")
                            vs, vr = await self.client.set_channel_var(self.peer_channel_id, "PLAY_FILE", sound_path)
                            log.info(f"[{self.channel_id[:8]}] Set PLAY_FILE={sound_path} on peer: status={vs}")
                            rs, rr = await self.client.redirect_channel(self.peer_channel_id, "ai-play", "s", "1")
                            log.info(f"[{self.channel_id[:8]}] Redirect peer to ai-play: status={rs}")
                            if rs == 200:
                                played = True
                        
                        if not played and self.asterisk_channel_name.startswith("PJSIP/"):
                            # Direct PJSIP in Stasis - redirect self
                            sound_path = media.replace("custom/", "")
                            vs, vr = await self.client.set_channel_var(self.channel_id, "PLAY_FILE", sound_path)
                            rs, rr = await self.client.redirect_channel(self.channel_id, "ai-play", "s", "1")
                            log.info(f"[{self.channel_id[:8]}] Redirect self to ai-play: status={rs}")
                            if rs == 200:
                                played = True
                        
                        if not played:
                            # Fallback: ARI playback (probably won't work but try)
                            status, resp = await self.client.play_sound(self.channel_id, media)
                            log.info(f"[{self.channel_id[:8]}] ARI fallback play: status={status} media={media}")
                        dur = get_media_duration(media) + 1.5
                        log.info(f"[{self.channel_id[:8]}] Playing {dur:.1f}s")
                        await asyncio.sleep(dur)
                turn_time = time.time() - turn_start
                log.info(f"[{self.channel_id[:8]}] Turn {self.turn_count} completed in {turn_time:.1f}s")
                if llm_result.get("hangup") or self.current_state in ("close", "finished"):
                    break
            if self.active:
                await self.client.hangup_channel(self.channel_id)
            log.info(f"[{self.channel_id[:8]}] Call ended, {self.turn_count} turns")
        except Exception as e:
            log.error(f"[{self.channel_id[:8]}] Error: {e}")
            import traceback
            log.error(traceback.format_exc())
            try: await self.client.hangup_channel(self.channel_id)
            except: pass

    async def _listen(self):
        try:
            await self._refresh_media_target()
            capture_name = self.pjsip_channel_name or self.peer_channel_name
            if capture_name:
                self.stt.peer_channel_name = capture_name
            return await self.stt.listen(timeout=STT_TIMEOUT, max_silence=STT_MAX_SILENCE)
        except Exception as e:
            log.error(f"[{self.channel_id[:8]}] Listen error: {e}")
            return ""


# ============================================================
# Main
# ============================================================
async def main():
    log.info(f"Starting ARI AI Sales Agent v5.0 (Yandex SpeechKit)...")
    log.info(f"STT mode: {STT_MODE}, TTS mode: {TTS_MODE}")
    if YC_API_KEY:
        log.info(f"Yandex API Key: {YC_API_KEY[:8]}...")
        log.info(f"Yandex Folder ID: {YC_FOLDER_ID}")
    else:
        log.warning("Yandex API Key not set! Using Whisper/Piper fallback")
    client = ARIClient()
    await client.connect()
    log.info("Agent v5.0 ready. Waiting for calls...")
    try:
        async for event in client.listen_events():
            etype = event.get("type", "")
            ch = event.get("channel", {})
            ch_id = ch.get("id", "unknown")
            caller = ch.get("caller", {}).get("number", "")
            if etype == "StasisStart":
                args = event.get("args") or []
                chvars = ch.get("channelvars", {})
                scenario = args[0] if len(args) >= 1 and args[0] else chvars.get("SCENARIO", "warm-call")
                # Detect mode from args
                call_mode = args[1] if len(args) >= 2 and args[1] else ""
                if call_mode == "outbound-caller":
                    greeting_mode = "ari"  # Direct PJSIP in Stasis
                elif call_mode == "bridge-peer":
                    greeting_mode = "dialplan-greeting"  # PJSIP redirected from dialplan
                else:
                    greeting_mode = call_mode if call_mode else "ari"
                log.info(f"New call: {ch_id[:8]} from {caller}, scenario={scenario}")
                handler = CallHandler(client, ch_id, scenario=scenario, caller_number=caller, greeting_mode=greeting_mode)
                active_calls[ch_id] = handler
                asyncio.create_task(handler.run())
            elif etype == "StasisEnd":
                handler = active_calls.get(ch_id)
                if handler:
                    handler.mark_ended()
                active_calls.pop(ch_id, None)
            elif etype == "ChannelHangupRequest":
                handler = active_calls.get(ch_id)
                if handler:
                    handler.mark_ended()
    except Exception as e:
        log.error(f"Main loop error: {e}")
    finally:
        await client.close()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Shutting down.")
