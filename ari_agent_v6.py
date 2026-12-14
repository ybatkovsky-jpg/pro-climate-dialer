#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy Asterisk/ARI/AMI route disabled; use middleware ESL")

"""ARI AI Sales Agent v6.0 — Про Климат (FIXED AUDIO)
Yandex SpeechKit STT (streaming gRPC) + TTS (HTTP API)

KEY FIX: PJSIP channel enters Stasis directly (not via Local/Dial bridge).
This gives ARI full control of the audio path through a mixing bridge.

Architecture:
  1. ARI originates PJSIP channel directly in Stasis
  2. Agent creates mixing bridge, adds channel
  3. Agent plays greeting + AI responses on bridge → caller HEARS it
  4. Agent captures audio via MixMonitor for STT
  5. Streaming STT via Yandex gRPC → fast recognition
  6. Fast TTS via Yandex HTTP → low latency

Also supports legacy Local channel flow with dialplan-greeting,
by redirecting the PJSIP peer to Stasis via Asterisk CLI.
"""

import asyncio, json, subprocess, os, sys, signal, logging, time, wave, struct, glob, threading, queue
import aiohttp

# --- Config ---
ARI_HOST = "127.0.0.1"
ARI_PORT = 8088
ARI_USER = "ai-user"
ARI_PASS = ""
APP_NAME = "ai-sales-agent"

# Yandex SpeechKit
YC_API_KEY = os.getenv("YC_API_KEY", "")
YC_FOLDER_ID = os.getenv("YC_FOLDER_ID", "")
TTS_VOICE = os.getenv("TTS_VOICE", "alena")
TTS_SPEED = float(os.getenv("TTS_SPEED", "1.1"))

# Fallback
PIPER_BIN = "/opt/piper/piper/piper/piper"
PIPER_VOICE = "/opt/piper/voices/irina.onnx"
PIPER_LIB = "/opt/piper/piper/piper"
REMOTE_STT_URL = os.getenv("REMOTE_STT_URL", "http://64.188.56.25:5100/transcribe")

STT_MODE = os.getenv("STT_MODE", "yandex-streaming")
TTS_MODE = os.getenv("TTS_MODE", "yandex")

LLM_API_URL = os.getenv("LLM_API_URL", "https://openrouter.ai/api/v1/chat/completions")
LLM_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-4o-mini")

TELPHIN_CALLER_ID = os.getenv("TELPHIN_CALLER_ID", "74212929876")
TELPHIN_ENDPOINT = os.getenv("TELPHIN_ENDPOINT", "endpoint-telphin")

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
log = logging.getLogger("ari-agent-v6")

active_calls = {}

# Check Yandex config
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
# Asterisk CLI helper
# ============================================================
def asterisk_cli(cmd):
    result = subprocess.run(['asterisk', '-rx', cmd], capture_output=True, timeout=10)
    return result.stdout.decode('utf-8', errors='replace').strip()


# ============================================================
# TTS
# ============================================================
def synthesize_yandex(text, sound_name):
    """Yandex SpeechKit TTS — fast, high quality"""
    import requests as r
    out_wav = os.path.join(SOUNDS_DIR, f"{sound_name}.wav")
    tmp_raw = os.path.join(TMP_DIR, f"{sound_name}_yandex.pcm")
    try:
        headers = {"Authorization": f"Api-Key {YC_API_KEY}"}
        params = {
            "text": text, "lang": "ru-RU", "voice": TTS_VOICE,
            "speed": str(TTS_SPEED), "format": "lpcm",
            "sampleRateHertz": "16000", "folderId": YC_FOLDER_ID,
        }
        t0 = time.time()
        resp = r.post("https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize",
                      headers=headers, params=params, timeout=10)
        if resp.status_code != 200:
            log.error(f"[TTS-Yandex] Error: {resp.status_code} {resp.text[:300]}")
            return ""
        synth_time = time.time() - t0
        log.info(f"[TTS-Yandex] Synthesized in {synth_time:.2f}s, {len(resp.content)} bytes")
        with open(tmp_raw, "wb") as f:
            f.write(resp.content)
        # Convert 16kHz PCM → 8kHz WAV for Asterisk
        subprocess.run(['ffmpeg', '-y', '-f', 's16le', '-ar', '16000', '-ac', '1',
                       '-i', tmp_raw, '-ar', '8000', '-ac', '1',
                       '-acodec', 'pcm_s16le', out_wav],
                      capture_output=True, timeout=15)
        stem = os.path.join(SOUNDS_DIR, sound_name)
        subprocess.run(['ffmpeg', '-y', '-f', 's16le', '-ar', '16000', '-ac', '1',
                       '-i', tmp_raw, '-ar', '8000', '-ac', '1',
                       '-f', 'mulaw', f'{stem}.ulaw'], capture_output=True, timeout=15)
        subprocess.run(['ffmpeg', '-y', '-f', 's16le', '-ar', '16000', '-ac', '1',
                       '-i', tmp_raw, '-ar', '8000', '-ac', '1',
                       '-f', 'alaw', f'{stem}.alaw'], capture_output=True, timeout=15)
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


def synthesize_piper(text, sound_name):
    """Piper TTS — local fallback"""
    tmp_wav = os.path.join(TMP_DIR, f"{sound_name}_raw.wav")
    out_wav = os.path.join(SOUNDS_DIR, f"{sound_name}.wav")
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = PIPER_LIB
    proc = subprocess.run(
        [PIPER_BIN, "--model", PIPER_VOICE, "--output_file", tmp_wav],
        input=text.encode('utf-8'), env=env, capture_output=True, timeout=30)
    if proc.returncode != 0:
        log.error(f"Piper error: {proc.stderr.decode()}")
        return ""
    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1',
                   '-acodec', 'pcm_s16le', out_wav], capture_output=True, timeout=15)
    stem = os.path.join(SOUNDS_DIR, sound_name)
    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1',
                   '-f', 'mulaw', f'{stem}.ulaw'], capture_output=True, timeout=15)
    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1',
                   '-f', 'alaw', f'{stem}.alaw'], capture_output=True, timeout=15)
    os.chmod(out_wav, 0o644)
    try:
        import pwd, grp
        os.chown(out_wav, pwd.getpwnam('asterisk').pw_uid, grp.getgrnam('asterisk').gr_gid)
    except: pass
    log.info(f"[TTS-Piper] Saved: {out_wav}")
    return f"custom/{sound_name}"


def synthesize(text, sound_name):
    if TTS_MODE == "yandex":
        result = synthesize_yandex(text, sound_name)
        if result:
            return result
        log.warning("[TTS] Yandex failed, falling back to Piper")
    return synthesize_piper(text, sound_name)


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
        for ext in ['.wav', '.gsm', '.ulaw', '.alaw', '.WAV']:
            path = os.path.join(SOUNDS_DIR, f'{stem}{ext}')
            if os.path.exists(path):
                try:
                    probe = subprocess.run(
                        ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                         '-of', 'default=noprint_wrappers=1:nokey=1', path],
                        capture_output=True, text=True, timeout=5)
                    val = (probe.stdout or '').strip()
                    if val:
                        return float(val)
                except: pass
                if path.lower().endswith('.wav'):
                    return get_wav_duration(path)
    return 5.0


# ============================================================
# STT: Yandex Streaming gRPC
# ============================================================
class YandexStreamingSTT:
    """Yandex SpeechKit streaming STT via gRPC.
    Reads MixMonitor file in chunks, streams to Yandex, gets real-time results."""

    def __init__(self, channel_id, asterisk_channel_name="", peer_channel_name=""):
        self.channel_id = channel_id
        self.asterisk_channel_name = asterisk_channel_name
        self.peer_channel_name = peer_channel_name
        self._self_started_mixmonitor = False

    async def listen(self, timeout=STT_TIMEOUT, max_silence=STT_MAX_SILENCE) -> str:
        if not YC_API_KEY or not YC_FOLDER_ID:
            log.warning("[STT-Yandex] Not configured, using remote Whisper")
            return await self._fallback_whisper(timeout, max_silence)

        rec_path = await self._start_capture()
        if not rec_path:
            return ""

        await asyncio.sleep(STT_SETTLE_SECS)

        # Try streaming first, fall back to file-based
        try:
            text = await self._streaming_transcribe(rec_path, timeout, max_silence)
            if text:
                return text
            log.warning("[STT-Yandex] Streaming returned empty, trying file-based")
        except Exception as e:
            log.warning(f"[STT-Yandex] Streaming error: {e}, trying file-based")

        return await self._file_based_yandex(rec_path, timeout, max_silence)

    async def _start_capture(self):
        # Find dialplan-started recording
        for pattern in [f"{REC_DIR}/telphin_*.wav", f"{REC_DIR}/novofon_*.wav"]:
            candidates = sorted(glob.glob(pattern), key=os.path.getmtime, reverse=True)
            for f in candidates[:5]:
                if time.time() - os.path.getmtime(f) < 120:
                    log.info(f"[STT] Using dialplan recording: {f}")
                    return f

        # Start our own MixMonitor (rx only for STT)
        capture_chan = self.peer_channel_name or self.asterisk_channel_name
        if not capture_chan:
            log.error(f"[STT] No capture channel for {self.channel_id}")
            return ""

        rec_name = f"ystt_{self.channel_id[:8]}_{int(time.time())}"
        rec_path = f"{REC_DIR}/{rec_name}.wav"
        # Use 'b' option to capture both directions (or 'br(rx_path)' for rx only)
        # MixMonitor: capture both directions (we filter in STT)
        asterisk_cli(f'mixmonitor start {capture_chan} {rec_path} b')
        self._self_started_mixmonitor = True
        log.info(f"[STT] Started MixMonitor on {capture_chan}: {rec_path}")
        return rec_path

    def _stop_capture(self):
        if self._self_started_mixmonitor:
            capture_chan = self.peer_channel_name or self.asterisk_channel_name
            if capture_chan:
                asterisk_cli(f'mixmonitor stop {capture_chan}')

    async def _streaming_transcribe(self, rec_path, timeout, max_silence):
        """Stream audio from MixMonitor file to Yandex gRPC STT."""
        import warnings; warnings.filterwarnings("ignore", category=DeprecationWarning); import audioop
        import grpc
        import yandex.cloud.ai.stt.v2.stt_service_pb2 as stt_pb2
        import yandex.cloud.ai.stt.v2.stt_service_pb2_grpc as stt_pb2_grpc

        ssl_creds = grpc.ssl_channel_credentials()
        channel = grpc.secure_channel("stt.api.cloud.yandex.net:443", ssl_creds)
        stub = stt_pb2_grpc.SttServiceStub(channel)

        audio_queue = queue.Queue()
        results = []
        stream_done = threading.Event()

        def request_generator():
            yield stt_pb2.StreamingRecognitionRequest(
                config=stt_pb2.RecognitionConfig(
                    specification=stt_pb2.RecognitionSpec(
                        language_code="ru-RU",
                        sample_rate_hertz=16000,
                        audio_encoding=stt_pb2.RecognitionSpec.LINEAR16_PCM,
                        partial_results=True,
                        single_utterance=True,
                        profanity_filter=False,
                        literature_text=True,
                    ),
                    folder_id=YC_FOLDER_ID,
                ),
            )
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
                for response in responses:
                    for chunk in response.chunks:
                        text = chunk.alternatives[0].text if chunk.alternatives else ""
                        is_final = chunk.final
                        results.append((text, is_final))
                        if is_final:
                            log.info(f"[STT-Yandex] FINAL: '{text}'")
                        elif text:
                            log.info(f"[STT-Yandex] Partial: '{text}'")
            except grpc.RpcError as e:
                log.error(f"[STT-Yandex] gRPC error: {e.code()} - {e.details()}")
            except Exception as e:
                log.error(f"[STT-Yandex] Reader error: {e}")

        reader_thread = threading.Thread(target=grpc_reader, daemon=True)
        reader_thread.start()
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

                # Check gRPC results
                if len(results) > last_result_count:
                    for text, is_final in results[last_result_count:]:
                        if is_final and text:
                            last_final_text = text
                        elif text and not speech_detected:
                            speech_detected = True
                    last_result_count = len(results)

                    if last_final_text:
                        await asyncio.sleep(0.3)
                        for text, is_final in results[last_result_count:]:
                            if is_final and text:
                                last_final_text = text
                        log.info(f"[STT-Yandex] Got final: '{last_final_text}'")
                        break

                # Read new audio from recording
                if not os.path.exists(rec_path):
                    continue
                try:
                    current_size = os.path.getsize(rec_path)
                except:
                    continue

                if current_size <= last_offset:
                    if speech_detected and last_result_count > 0:
                        if silence_start is None:
                            silence_start = time.time()
                        elif time.time() - silence_start > max_silence:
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
                                if not speech_detected and new_data_size > 3000:
                                    speech_detected = True
                                silence_start = None
                        except Exception as e:
                            log.warning(f"[STT-Yandex] Resample error: {e}")

            audio_queue.put(None)
            stream_done.set()
            await asyncio.sleep(1.0)

            for text, is_final in results:
                if is_final and text:
                    last_final_text = text

        finally:
            stream_done.set()
            audio_queue.put(None)
            channel.close()

        self._stop_capture()
        return last_final_text

    async def _file_based_yandex(self, rec_path, timeout, max_silence):
        """Fallback: send whole file to Yandex sync API"""
        import requests as r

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

        self._stop_capture()
        await asyncio.sleep(0.5)

        if not os.path.exists(rec_path) or os.path.getsize(rec_path) < 1000:
            return ""

        raw_path = rec_path.replace(".wav", "_16k.pcm")
        subprocess.run(["ffmpeg", "-y", "-i", rec_path, "-ar", "16000", "-ac", "1",
                       "-f", "s16le", "-acodec", "pcm_s16le", raw_path],
                      capture_output=True, timeout=15)
        if not os.path.exists(raw_path):
            return ""

        try:
            with open(raw_path, "rb") as f:
                audio_data = f.read()
            t0 = time.time()
            headers = {"Authorization": f"Api-Key {YC_API_KEY}"}
            params = {"lang": "ru-RU", "folderId": YC_FOLDER_ID,
                     "format": "lpcm", "sampleRateHertz": "16000"}
            resp = r.post("https://stt.api.cloud.yandex.net/speech/v1/stt:recognize",
                         headers=headers, params=params, data=audio_data, timeout=30)
            stt_time = time.time() - t0
            if resp.status_code == 200:
                text = resp.json().get("result", "").strip()
                log.info(f"[STT-Yandex-File] {stt_time:.2f}s: '{text}'")
                return text
            else:
                log.error(f"[STT-Yandex-File] Error: {resp.status_code}")
                return ""
        except Exception as e:
            log.error(f"[STT-Yandex-File] Error: {e}")
            return ""
        finally:
            try: os.remove(raw_path)
            except: pass

    async def _fallback_whisper(self, timeout, max_silence):
        """Fallback to remote Whisper STT"""
        import requests as r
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

        self._stop_capture()
        await asyncio.sleep(0.5)

        if not os.path.exists(rec_path) or os.path.getsize(rec_path) < 1000:
            return ""

        conv_path = rec_path.replace(".wav", "_16k.wav")
        subprocess.run(["ffmpeg", "-y", "-i", rec_path, "-ar", "16000", "-ac", "1",
                       "-acodec", "pcm_s16le", conv_path],
                      capture_output=True, timeout=15)
        if not os.path.exists(conv_path):
            return ""

        try:
            with open(conv_path, "rb") as f:
                files = {"file": (os.path.basename(conv_path), f, "audio/wav")}
                resp = r.post(REMOTE_STT_URL, files=files, data={"language": "ru"}, timeout=30)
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


# ============================================================
# LLM
# ============================================================
def ask_llm(user_text, history, scenario="warm-call"):
    import requests as r
    system = SYSTEM_PROMPT.format(scenario=scenario)
    messages = [{"role": "system", "content": system}]
    for h in history[-12:]:
        messages.append(h)
    messages.append({"role": "user", "content": user_text})
    headers = {"Authorization": f"Bearer {LLM_API_KEY}", "Content-Type": "application/json"}
    payload = {"model": LLM_MODEL, "messages": messages, "temperature": 0.7, "max_tokens": 300}
    try:
        t0 = time.time()
        resp = r.post(LLM_API_URL, json=payload, headers=headers, timeout=15)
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
                return {"reply": reply, "state": state, "next_state": next_state,
                        "hangup": hangup, "crm_action": crm_action}
            except json.JSONDecodeError:
                log.warning(f"[LLM] Non-JSON: {content[:200]}")
                return {"reply": content.strip()[:200], "state": scenario,
                        "next_state": scenario, "hangup": False, "crm_action": ""}
        else:
            log.error(f"[LLM] API error: {resp.status_code}")
            return {"reply": "Извините, перезвоните позже.", "state": "error",
                    "next_state": "error", "hangup": True, "crm_action": ""}
    except Exception as e:
        log.error(f"[LLM] Exception: {e}")
        return {"reply": "", "state": "error", "next_state": "error",
                "hangup": True, "crm_action": ""}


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

    async def answer_channel(self, channel_id):
        return await self.api_post(f"/channels/{channel_id}/answer")

    async def play_sound(self, channel_id, media, lang=None):
        params = {"media": f"sound:{media}"}
        if lang: params["lang"] = lang
        return await self.api_post(f"/channels/{channel_id}/play", params=params)

    async def play_bridge_sound(self, bridge_id, media, lang=None):
        params = {"media": f"sound:{media}"}
        if lang: params["lang"] = lang
        return await self.api_post(f"/bridges/{bridge_id}/play", params=params)

    async def create_bridge(self, bridge_type="mixing", bridge_id=None, name=None):
        params = {"type": bridge_type}
        if bridge_id: params["bridgeId"] = bridge_id
        if name: params["name"] = name
        url = f"{self.base_url}/ari/bridges"
        async with self.session.post(url, auth=self.auth, params=params) as resp:
            text = await resp.text()
            return resp.status, text

    async def add_channel_to_bridge(self, bridge_id, channel_id):
        url = f"{self.base_url}/ari/bridges/{bridge_id}/addChannel"
        async with self.session.post(url, auth=self.auth,
                                     params={"channel": channel_id}) as resp:
            text = await resp.text()
            return resp.status, text

    async def get_channel_var(self, channel_id, variable):
        status, text = await self.api_get(f"/channels/{channel_id}/variable",
                                          params={"variable": variable})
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

    async def wait_for_channel_state(self, channel_id, target_state="Up",
                                     timeout=40, poll_interval=0.5):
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
# Call Handler — PJSIP direct in Stasis
# ============================================================
class CallHandler:
    """Handles an outbound AI call with PJSIP channel directly in Stasis.

    Two modes:
    1. 'direct-pjsip': PJSIP channel entered Stasis directly (via ARI originate)
       → Create bridge, add channel, play on bridge. Audio WORKS.
    2. 'dialplan-greeting': Local;1 entered Stasis (old flow via U macro)
       → Find PJSIP peer, redirect to Stasis, create bridge. Audio WORKS.
    """

    def __init__(self, client, channel_id, scenario="warm-call",
                 caller_number="", greeting_mode="ari"):
        self.client = client
        self.channel_id = channel_id
        self.scenario = scenario
        self.caller_number = caller_number
        self.greeting_mode = greeting_mode
        self.history = []
        self.current_state = "greeting"
        self.turn_count = 0
        self.max_turns = 15
        self.active = True
        self.asterisk_channel_name = ""

        # Bridge management
        self.bridge_id = ""
        self.own_bridge = False

        # Peer channel (PJSIP)
        self.peer_channel_id = ""
        self.peer_channel_name = ""

        # STT
        self.stt = None

    def mark_ended(self):
        self.active = False

    async def _find_peer_pjsip(self):
        """Find the PJSIP channel in the same call (linkedid)."""
        try:
            channels = await self.client.list_channels()
            self.linkedid = await self.client.get_channel_var(
                self.channel_id, "CHANNEL(linkedid)")

            if not self.linkedid:
                return

            for ch in channels:
                cid = ch.get("id", "")
                name = ch.get("name", "")
                if cid == self.channel_id:
                    continue
                linked = await self.client.get_channel_var(cid, "CHANNEL(linkedid)")
                if linked != self.linkedid:
                    continue
                if name.startswith("PJSIP/"):
                    self.peer_channel_id = cid
                    self.peer_channel_name = name
                    log.info(f"[{self.channel_id[:8]}] Found PJSIP peer: {name}")
                    return
        except Exception as e:
            log.warning(f"[{self.channel_id[:8]}] Find peer failed: {e}")

    async def _redirect_pjsip_to_stasis(self):
        """Redirect the PJSIP peer channel to Stasis using Asterisk CLI.
        This is needed for the old Local channel flow."""
        if not self.peer_channel_name:
            await self._find_peer_pjsip()

        if not self.peer_channel_name:
            log.error(f"[{self.channel_id[:8]}] No PJSIP peer to redirect")
            return False

        # Use Asterisk CLI to redirect PJSIP to a Stasis-entering context
        result = asterisk_cli(f'channel redirect {self.peer_channel_name} stasis-join s 1')
        log.info(f"[{self.channel_id[:8]}] PJSIP redirect: {result}")
        if "Unable" in result or "Error" in result:
            log.error(f"[{self.channel_id[:8]}] PJSIP redirect failed: {result}")
            return False
        return True

    async def _create_bridge(self):
        """Create a mixing bridge for audio."""
        if self.bridge_id:
            return True
        status, resp = await self.client.create_bridge("mixing")
        if status == 200:
            bridge_data = json.loads(resp)
            self.bridge_id = bridge_data.get("id", "")
            self.own_bridge = True
            log.info(f"[{self.channel_id[:8]}] Bridge created: {self.bridge_id}")
            return True
        else:
            log.error(f"[{self.channel_id[:8]}] Bridge creation failed: {status}")
            return False

    async def _add_to_bridge(self, channel_id):
        """Add a channel to our bridge."""
        if not self.bridge_id:
            return False
        status, resp = await self.client.add_channel_to_bridge(self.bridge_id, channel_id)
        log.info(f"[{self.channel_id[:8]}] Add {channel_id[:8]} to bridge: {status}")
        return status == 204 or status == 200

    async def _play_on_bridge(self, media):
        """Play audio on the bridge — heard by ALL channels in the bridge."""
        if not self.bridge_id:
            log.error(f"[{self.channel_id[:8]}] No bridge to play on")
            return 0, "No bridge"
        status, resp = await self.client.play_bridge_sound(self.bridge_id, media)
        log.info(f"[{self.channel_id[:8]}] Bridge play: status={status} media={media}")
        return status, resp

    async def _play_on_channel(self, channel_id, media):
        """Play audio on a specific channel."""
        status, resp = await self.client.play_sound(channel_id, media)
        log.info(f"[{self.channel_id[:8]}] Channel play {channel_id[:8]}: status={status} media={media}")
        return status, resp

    async def _play(self, media):
        """Play audio using the best available method.
        
        CRITICAL FIX: For PJSIP direct mode (single channel in Stasis),
        channel play works but bridge play does NOT deliver audio to the 
        remote party. Bridge play returns 201 but audio is lost.
        
        Strategy:
        - PJSIP direct mode: play directly on the PJSIP channel
        - Multi-party mode: play on bridge
        """
        # For PJSIP direct mode — play directly on the channel
        # This is the ONLY method that actually delivers audio to the caller
        is_pjsip_direct = self.asterisk_channel_name and self.asterisk_channel_name.startswith("PJSIP/")
        
        if is_pjsip_direct:
            # Channel play sends audio directly through RTP to the caller
            log.info(f"[{self.channel_id[:8]}] PJSIP direct: using CHANNEL play (not bridge)")
            status, resp = await self._play_on_channel(self.channel_id, media)
            if status in (200, 201):
                return True
            log.warning(f"[{self.channel_id[:8]}] Channel play failed ({status}), trying bridge")
        
        # Try bridge play (works for multi-party calls)
        if self.bridge_id:
            status, resp = await self._play_on_bridge(media)
            if status in (200, 201):
                return True

        # Try playing on PJSIP peer channel
        if self.peer_channel_id:
            status, resp = await self._play_on_channel(self.peer_channel_id, media)
            if status in (200, 201):
                return True

        # Fallback: play on our own channel
        status, resp = await self._play_on_channel(self.channel_id, media)
        return status in (200, 201)

    async def run(self):
        """Main call handler loop."""
        try:
            log.info(f"[{self.channel_id[:8]}] Call started, mode={self.greeting_mode}, "
                     f"stt={STT_MODE}, tts={TTS_MODE}")

            ch_info = await self.client.get_channel_info(self.channel_id)
            if ch_info:
                self.asterisk_channel_name = ch_info.get("name", "")
            log.info(f"[{self.channel_id[:8]}] Channel: {self.asterisk_channel_name}")

            is_pjsip = self.asterisk_channel_name.startswith("PJSIP/")

            # === MODE 1: PJSIP direct in Stasis ===
            if is_pjsip:
                log.info(f"[{self.channel_id[:8]}] PJSIP direct mode — full control!")

                # Wait for the remote party to answer
                ch_info = await self.client.get_channel_info(self.channel_id)
                if ch_info and ch_info.get("state") != "Up":
                    log.info(f"[{self.channel_id[:8]}] Waiting for answer...")
                    ch_info = await self.client.wait_for_channel_state(
                        self.channel_id, target_state="Up", timeout=40)
                    state = ch_info.get("state") if ch_info else "unknown"
                    if state != "Up":
                        log.warning(f"[{self.channel_id[:8]}] Not answered (state={state})")
                        await self.client.hangup_channel(self.channel_id)
                        return
                    log.info(f"[{self.channel_id[:8]}] Answered!")
                else:
                    log.info(f"[{self.channel_id[:8]}] Channel already Up, skipping wait")

                # CRITICAL FIX: Explicit Answer() to ensure two-way audio
                log.info(f"[{self.channel_id[:8]}] Sending explicit Answer()...")
                await self.client.answer_channel(self.channel_id)
                log.info(f"[{self.channel_id[:8]}] Answer() sent, verifying state...")
                ch_v = await self.client.get_channel_info(self.channel_id)
                log.info(f"[{self.channel_id[:8]}] State after Answer(): {ch_v.get('state') if ch_v else 'NONE'}")

                # Create bridge and add PJSIP channel
                if not await self._create_bridge():
                    log.error(f"[{self.channel_id[:8]}] Cannot create bridge")
                    await self.client.hangup_channel(self.channel_id)
                    return

                await self._add_to_bridge(self.channel_id)

                # Get caller number from channel
                if not self.caller_number:
                    self.caller_number = await self.client.get_channel_var(
                        self.channel_id, "CALLERID(num)")

                # Init STT — MixMonitor on PJSIP channel
                self.stt = YandexStreamingSTT(
                    self.channel_id,
                    asterisk_channel_name=self.asterisk_channel_name,
                    peer_channel_name=self.asterisk_channel_name  # Same channel for direct PJSIP
                )

            # === MODE 2: Local channel with dialplan-greeting (old flow) ===
            elif self.greeting_mode == "dialplan-greeting":
                log.info(f"[{self.channel_id[:8]}] Legacy dialplan-greeting mode")

                # The greeting was already played by the dialplan
                self.current_state = "awaiting_response"

                # Find the PJSIP peer
                await self._find_peer_pjsip()

                # Try to redirect PJSIP to Stasis for audio control
                pjsip_in_stasis = False
                if self.peer_channel_name:
                    pjsip_in_stasis = await self._redirect_pjsip_to_stasis()

                # Create bridge if we have PJSIP
                if pjsip_in_stasis or self.peer_channel_id:
                    await self._create_bridge()
                    await self._add_to_bridge(self.channel_id)
                    if pjsip_in_stasis:
                        # PJSIP will re-enter Stasis — we'll add it to bridge later
                        pass

                # Init STT
                capture_channel = self.peer_channel_name or self.asterisk_channel_name
                self.stt = YandexStreamingSTT(
                    self.channel_id,
                    asterisk_channel_name=self.asterisk_channel_name,
                    peer_channel_name=capture_channel
                )

            # === MODE 3: Generic ARI mode ===
            else:
                log.info(f"[{self.channel_id[:8]}] Generic ARI mode")

                ch_info = await self.client.get_channel_info(self.channel_id)
                if ch_info and ch_info.get("state") != "Up":
                    await self.client.answer_channel(self.channel_id)
                    await self.client.wait_for_channel_state(
                        self.channel_id, target_state="Up", timeout=10)

                await self._find_peer_pjsip()

                # Create bridge
                await self._create_bridge()
                await self._add_to_bridge(self.channel_id)

                if self.peer_channel_id:
                    await self._add_to_bridge(self.peer_channel_id)

                capture_channel = self.peer_channel_name or self.asterisk_channel_name
                self.stt = YandexStreamingSTT(
                    self.channel_id,
                    asterisk_channel_name=self.asterisk_channel_name,
                    peer_channel_name=capture_channel
                )

            # === Dialog loop ===
            while self.turn_count < self.max_turns:
                if not self.active:
                    break
                self.turn_count += 1
                turn_start = time.time()
                log.info(f"[{self.channel_id[:8]}] === Turn {self.turn_count}, "
                         f"state={self.current_state} ===")

                # Generate AI response
                if self.turn_count == 1 and self.current_state == "greeting":
                    user_input = (f"Начни звонок. Сценарий: {self.scenario}. "
                                  f"Номер клиента: {self.caller_number}. State: greeting")
                else:
                    log.info(f"[{self.channel_id[:8]}] Listening to caller...")
                    listen_start = time.time()
                    user_input = await self._listen()
                    listen_time = time.time() - listen_start
                    log.info(f"[{self.channel_id[:8]}] Listen {listen_time:.1f}s, "
                             f"heard: '{user_input}'")
                    if not self.active:
                        break
                    if not user_input.strip():
                        user_input = "[клиент молчит]"

                llm_result = ask_llm(user_input, self.history, self.scenario)
                reply_text = llm_result.get("reply", "")
                self.current_state = llm_result.get("next_state",
                    llm_result.get("state", self.current_state))
                self.history.append({"role": "user", "content": user_input})
                self.history.append({"role": "assistant",
                                    "content": json.dumps(llm_result, ensure_ascii=False)})

                # TTS + Play
                if reply_text and self.active:
                    tts_start = time.time()
                    sound_name = f"t{self.turn_count}_{self.channel_id[:8]}"
                    media = synthesize(reply_text, sound_name)
                    tts_time = time.time() - tts_start
                    log.info(f"[{self.channel_id[:8]}] TTS {tts_time:.1f}s, media={media}")

                    if media:
                        ch_info = await self.client.get_channel_info(self.channel_id)
                        if not ch_info or ch_info.get('state') == 'Destroyed':
                            self.active = False
                            break

                        # Refresh peer/bridge if needed
                        if not self.peer_channel_id and self.greeting_mode == "dialplan-greeting":
                            await self._find_peer_pjsip()

                        played = await self._play(media)
                        dur = get_media_duration(media) + 1.0
                        log.info(f"[{self.channel_id[:8]}] Playing {dur:.1f}s")
                        await asyncio.sleep(dur)

                turn_time = time.time() - turn_start
                log.info(f"[{self.channel_id[:8]}] Turn {self.turn_count} "
                         f"completed in {turn_time:.1f}s")

                if llm_result.get("hangup") or self.current_state in ("close", "finished"):
                    log.info(f"[{self.channel_id[:8]}] Call ending, "
                             f"state={self.current_state}")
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
            if self.stt:
                return await self.stt.listen(timeout=STT_TIMEOUT,
                                             max_silence=STT_MAX_SILENCE)
            return ""
        except Exception as e:
            log.error(f"[{self.channel_id[:8]}] Listen error: {e}")
            return ""


# ============================================================
# Main event loop
# ============================================================
async def main():
    log.info(f"Starting ARI AI Sales Agent v6.0...")
    log.info(f"STT mode: {STT_MODE}, TTS mode: {TTS_MODE}")
    if YC_API_KEY:
        log.info(f"Yandex API Key: {YC_API_KEY[:8]}...")
        log.info(f"Yandex Folder ID: {YC_FOLDER_ID}")

    client = ARIClient()
    await client.connect()
    log.info("Agent v6.0 ready. Waiting for calls...")

    try:
        async for event in client.listen_events():
            etype = event.get("type", "")
            ch = event.get("channel", {})
            ch_id = ch.get("id", "unknown")
            caller = ch.get("caller", {}).get("number", "")

            if etype == "StasisStart":
                args = event.get("args") or []
                chvars = ch.get("channelvars", {})

                # Parse scenario and mode from args
                scenario = args[0] if len(args) >= 1 and args[0] else "warm-call"
                call_mode = args[1] if len(args) >= 2 and args[1] else ""

                # Determine greeting mode
                if call_mode == "outbound-callee":
                    # PJSIP channel originated directly in Stasis
                    greeting_mode = "direct-pjsip"
                elif call_mode == "dialplan-greeting":
                    # Local;2 entered Stasis from U(play-greeting) macro
                    greeting_mode = "dialplan-greeting"
                elif call_mode == "bridge-peer":
                    # PJSIP redirected to Stasis (from _redirect_pjsip_to_stasis)
                    greeting_mode = "bridge-peer"
                    # This is a peer channel — link it to existing call handler
                    linkedid = ""
                    try:
                        linkedid = await client.get_channel_var(ch_id, "CHANNEL(linkedid)")
                    except: pass

                    # Find the existing handler for this call
                    handler = None
                    for hid, h in active_calls.items():
                        if getattr(h, 'linkedid', '') == linkedid:
                            handler = h
                            break

                    if handler:
                        # Add PJSIP peer to the existing handler's bridge
                        ch_info = await client.get_channel_info(ch_id)
                        if ch_info:
                            handler.peer_channel_id = ch_id
                            handler.peer_channel_name = ch_info.get("name", "")
                            log.info(f"[{ch_id[:8]}] Bridge-peer linked: "
                                     f"{handler.peer_channel_name}")

                        if handler.bridge_id:
                            status, _ = await client.add_channel_to_bridge(
                                handler.bridge_id, ch_id)
                            log.info(f"[{ch_id[:8]}] Added to bridge: {status}")

                        # Don't create a new handler for this channel
                        continue
                    else:
                        log.warning(f"[{ch_id[:8]}] No existing handler for bridge-peer")
                        greeting_mode = "direct-pjsip"  # Treat as standalone
                else:
                    greeting_mode = "ari"

                log.info(f"📞 New call: {ch_id[:8]} from {caller}, "
                         f"scenario={scenario}, mode={greeting_mode}")

                handler = CallHandler(client, ch_id, scenario=scenario,
                                     caller_number=caller,
                                     greeting_mode=greeting_mode)
                active_calls[ch_id] = handler
                asyncio.create_task(handler.run())

            elif etype == "StasisEnd":
                log.info(f"📞 Call ended: {ch_id[:8]}")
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
