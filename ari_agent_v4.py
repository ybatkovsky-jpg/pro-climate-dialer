# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy Asterisk/ARI/AMI route disabled; use middleware ESL")

import requests
#!/usr/bin/env python3
"""ARI AI Sales Agent v4.0 — Про Климат
STT via MixMonitor (Asterisk CLI) + Vosk, DialogManager + Piper TTS

Key change from v3: MixMonitor reliably writes audio to disk,
unlike ARI /channels/{id}/record which silently fails.
"""

import asyncio, json, subprocess, tempfile, os, sys, signal, logging, time, wave, struct, glob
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

VOSK_MODEL_PATH = "/opt/vosk-models/vosk-model-small-ru-0.22"

# Remote STT via faster-whisper on 64.188.56.25
REMOTE_STT_URL = os.getenv("REMOTE_STT_URL", "http://64.188.56.25:5100/transcribe")
STT_MODE = os.getenv("STT_MODE", "streaming")  # "streaming" = Vosk WS, "remote" = faster-whisper, "local" = Vosk
VOSK_WS_URL = os.getenv("VOSK_WS_URL", "ws://64.188.56.25:5200")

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
log = logging.getLogger("ari-agent-v4")

active_calls = {}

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
# TTS: Piper
# ============================================================
def synthesize(text, sound_name):
    tmp_wav = os.path.join(TMP_DIR, f"{sound_name}_raw.wav")
    out_wav = os.path.join(SOUNDS_DIR, f"{sound_name}.wav")

    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = PIPER_LIB

    proc = subprocess.run(
        [PIPER_BIN, "--model", PIPER_VOICE, "--output_file", tmp_wav],
        input=text.encode('utf-8'), env=env,
        capture_output=True, timeout=30,
    )
    if proc.returncode != 0:
        log.error(f"Piper error: {proc.stderr.decode()}")
        return ""

    subprocess.run(
        ['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1',
         '-acodec', 'pcm_s16le', out_wav],
        capture_output=True, timeout=15
    )
    stem = os.path.join(SOUNDS_DIR, sound_name)
    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1', '-f', 'mulaw', f'{stem}.ulaw'], capture_output=True, timeout=15)
    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1', '-f', 'alaw', f'{stem}.alaw'], capture_output=True, timeout=15)
    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '16000', '-ac', '1', '-f', 's16le', f'{stem}.sln16'], capture_output=True, timeout=15)

    os.chmod(out_wav, 0o644)
    for extra in [f'{stem}.ulaw', f'{stem}.alaw', f'{stem}.sln16']:
        try:
            os.chmod(extra, 0o644)
        except Exception:
            pass
    try:
        import pwd, grp
        uid = pwd.getpwnam('asterisk').pw_uid
        gid = grp.getgrnam('asterisk').gr_gid
        os.chown(out_wav, uid, gid)
    except Exception:
        pass

    log.info(f"TTS: {out_wav} ({os.path.getsize(out_wav)} bytes)")
    return f"custom/{sound_name}"


def get_wav_duration(path):
    try:
        with wave.open(path, 'r') as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:
        return 5.0


def get_media_duration(media):
    """Resolve Asterisk media name like custom/foo to file duration."""
    name = media.replace('sound:', '')
    if name.startswith('custom/'):
        stem = name.split('/', 1)[1]
        candidates = [
            os.path.join(SOUNDS_DIR, f'{stem}.wav'),
            os.path.join(SOUNDS_DIR, f'{stem}.gsm'),
            os.path.join(SOUNDS_DIR, f'{stem}.ulaw'),
            os.path.join(SOUNDS_DIR, f'{stem}.alaw'),
            os.path.join(SOUNDS_DIR, f'{stem}.sln16'),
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
                except Exception:
                    pass
                if path.lower().endswith('.wav'):
                    return get_wav_duration(path)
    return 5.0


# ============================================================
# MixMonitor helpers
# ============================================================
def asterisk_cli(cmd):
    """Execute Asterisk CLI command"""
    result = subprocess.run(
        ['asterisk', '-rx', cmd],
        capture_output=True, timeout=10
    )
    output = result.stdout.decode('utf-8', errors='replace').strip()
    return output


def start_mixmonitor(channel_name, rec_path, rx_path=None):
    """Start MixMonitor on a channel via Asterisk CLI.
    Prefer receive-only capture for STT to avoid transcribing bot playback."""
    if rx_path:
        options = f'br({rx_path})'
    else:
        options = 'b'
    cmd = f'mixmonitor start {channel_name} {rec_path} {options}'
    output = asterisk_cli(cmd)
    log.info(f"[MixMonitor] Start: {cmd} → {output}")
    return output


def stop_mixmonitor(channel_name):
    """Stop MixMonitor on a channel via Asterisk CLI"""
    cmd = f'mixmonitor stop {channel_name}'
    output = asterisk_cli(cmd)
    log.info(f"[MixMonitor] Stop: {cmd} → {output}")
    return output


# ============================================================
# STT: MixMonitor + Vosk
# ============================================================
class MixMonitorSTT:
    """Listen to caller via MixMonitor (writes to disk) + Vosk transcription"""

    def __init__(self, channel_id, asterisk_channel_name="", peer_channel_name=""):
        self.channel_id = channel_id
        self.asterisk_channel_name = asterisk_channel_name
        self.peer_channel_name = peer_channel_name
        self.vosk_model = None

    def _load_vosk(self):
        if STT_MODE == "remote":
            log.info("[STT] Using remote Whisper STT, skipping Vosk load")
            return
        if self.vosk_model is None:
            from vosk import Model
            self.vosk_model = Model(VOSK_MODEL_PATH)
            log.info("[STT] Vosk model loaded")

    def _get_asterisk_channel_name(self):
        """Resolve ARI channel ID to Asterisk channel name for MixMonitor"""
        if self.asterisk_channel_name:
            return self.asterisk_channel_name

        # Try to find the channel name via 'core show channels'
        output = asterisk_cli('core show channels concise')
        for line in output.split('\n'):
            if self.channel_id in line and line.strip():
                parts = line.split('!')
                if parts and len(parts) > 0:
                    chan_name = parts[0].strip()
                    if chan_name:
                        self.asterisk_channel_name = chan_name
                        return chan_name
        return None

    async def listen(self, timeout=STT_TIMEOUT, max_silence=STT_MAX_SILENCE) -> str:
        """
        Record caller speech via dialplan MixMonitor + Vosk.
        The dialplan starts MixMonitor on the ;2 Local channel before Dial(),
        which properly captures both directions of the call.
        We read from that recording file instead of starting our own MixMonitor.
        """
        self._load_vosk()

        # Find the dialplan recording file (started in extensions.conf)
        # Pattern: telphin_{uniqueid}.wav or novofon_{uniqueid}.wav
        import glob
        rec_pattern = f"{REC_DIR}/telphin_*.wav"
        rec_pattern2 = f"{REC_DIR}/novofon_*.wav"
        
        # Find the most recent recording file
        candidates = sorted(
            glob.glob(rec_pattern) + glob.glob(rec_pattern2),
            key=os.path.getmtime, reverse=True
        )
        
        dialplan_rec = None
        for f in candidates[:5]:
            if time.time() - os.path.getmtime(f) < 120:  # Created in last 2 min
                dialplan_rec = f
                log.info(f"[STT] Using dialplan recording: {f}")
                break
        
        if not dialplan_rec:
            # Fallback: try to start MixMonitor ourselves (old approach)
            log.warning("[STT] No dialplan recording found, falling back to self-started MixMonitor")
            capture_chan = self.peer_channel_name if self.peer_channel_name else self._get_asterisk_channel_name()
            if not capture_chan:
                log.error(f"[STT] Cannot resolve capture channel for {self.channel_id}")
                return ""
            rec_name = f"stt_{self.channel_id[:8]}_{int(time.time())}"
            rec_path = f"{REC_DIR}/{rec_name}.wav"
            start_mixmonitor(capture_chan, rec_path)
            dialplan_rec = rec_path
            self._self_started_mixmonitor = True
        else:
            self._self_started_mixmonitor = False

        # Wait briefly for media path to settle
        await asyncio.sleep(STT_SETTLE_SECS)

        # Track the file size at the START of listening
        # (to skip past the greeting audio that was already recorded)
        initial_size = 0
        if os.path.exists(dialplan_rec):
            initial_size = os.path.getsize(dialplan_rec)
        log.info(f"[STT] Initial recording size: {initial_size} bytes, waiting for new speech...")

        # Poll for NEW audio being added to the recording
        start_time = time.time()
        last_size = initial_size
        silence_start = None
        speech_detected = False
        new_audio_start = None

        while time.time() - start_time < timeout:
            await asyncio.sleep(0.5)

            if not os.path.exists(dialplan_rec):
                continue

            current_size = os.path.getsize(dialplan_rec)

            # Check for NEW audio beyond what was there when we started listening
            new_bytes = current_size - initial_size
            if new_bytes > 2000:  # Significant new audio
                if not speech_detected:
                    speech_detected = True
                    new_audio_start = current_size
                    log.info(f"[STT] New speech detected, {new_bytes} new bytes")
                if current_size > last_size + 500:
                    # Still growing = someone is speaking
                    silence_start = None
                    last_size = current_size
                else:
                    # Not growing = silence after speech
                    if silence_start is None:
                        silence_start = time.time()
                    elif time.time() - silence_start > max_silence:
                        log.info(f"[STT] Silence detected after {time.time()-start_time:.1f}s")
                        break
            else:
                last_size = current_size

        # Stop our own MixMonitor if we started one
        if self._self_started_mixmonitor:
            capture_chan = self.peer_channel_name if self.peer_channel_name else self._get_asterisk_channel_name()
            if capture_chan:
                stop_mixmonitor(capture_chan)

        # Wait for file to be finalized
        await asyncio.sleep(0.5)

        # Extract just the new portion of audio for STT
        # This avoids transcribing the greeting that was already played
        stt_path = dialplan_rec
        if speech_detected and initial_size > 0:
            # Extract the new portion using ffmpeg
            # Calculate the time offset of the new audio
            # 8kHz 16-bit mono = 16000 bytes/sec + 44 byte WAV header
            bytes_per_sec = 16000
            skip_secs = max(0, (initial_size - 44) / bytes_per_sec)
            
            extract_path = dialplan_rec.replace('.wav', f'_new_{int(time.time())}.wav')
            extract_proc = subprocess.run(
                ['ffmpeg', '-y', '-i', dialplan_rec, '-ss', str(skip_secs),
                 '-ar', '16000', '-ac', '1', '-acodec', 'pcm_s16le', extract_path],
                capture_output=True, timeout=15
            )
            if os.path.exists(extract_path) and os.path.getsize(extract_path) > 1000:
                stt_path = extract_path
                log.info(f"[STT] Using extracted new audio: {stt_path} (skip {skip_secs:.1f}s)")
            else:
                # Fallback: convert the whole file
                log.warning(f"[STT] Extract failed, converting whole file")

        log.info(f"[STT] Transcribing: {stt_path}")
        
        if not os.path.exists(stt_path):
            log.warning(f"[STT] No recording at {stt_path}")
            return ""

        file_size = os.path.getsize(stt_path)
        log.info(f"[STT] Recording: {stt_path} ({file_size} bytes, speech={speech_detected})")

        if file_size < 1000:
            log.info("[STT] Recording too small, treating as silence")
            return ""

        return self._transcribe(stt_path)

    def _transcribe(self, wav_path):
        if STT_MODE == "remote":
            return self._transcribe_remote(wav_path)
        else:
            return self._transcribe_local(wav_path)

    def _transcribe_remote(self, wav_path):
        """Transcribe using remote faster-whisper service on 64.188.56.25"""
        # Ensure 16kHz WAV for best results
        conv_path = wav_path
        try:
            with wave.open(wav_path, "rb") as wf:
                sr = wf.getframerate()
                log.info(f"[STT] Input file sample rate: {sr}Hz, channels: {wf.getnchannels()}")
                if sr != 16000 or wf.getnchannels() != 1:
                    conv_path = wav_path.replace(".wav", "_16k.wav")
                    subprocess.run(
                        ["ffmpeg", "-y", "-i", wav_path, "-ar", "16000", "-ac", "1",
                         "-acodec", "pcm_s16le", conv_path],
                        capture_output=True, timeout=15
                    )
        except Exception as e:
            log.warning(f"[STT] Wave check failed ({e}), converting anyway")
            conv_path = wav_path.replace(".wav", "_16k.wav")
            subprocess.run(
                ["ffmpeg", "-y", "-i", wav_path, "-ar", "16000", "-ac", "1",
                 "-acodec", "pcm_s16le", conv_path],
                capture_output=True, timeout=15
            )

        if not os.path.exists(conv_path):
            log.error(f"[STT] Conversion failed for {wav_path}")
            return ""

        try:
            with open(conv_path, "rb") as f:
                files = {"file": (os.path.basename(conv_path), f, "audio/wav")}
                resp = requests.post(
                    REMOTE_STT_URL,
                    files=files,
                    data={"language": "ru"},
                    timeout=30
                )
            if resp.status_code == 200:
                result = resp.json()
                text = result.get("text", "").strip()
                lang = result.get("language", "unknown")
                prob = result.get("language_probability", 0)
                log.info(f"[STT] Remote Whisper result: '{text}' (lang={lang}, prob={prob})")
            else:
                log.error(f"[STT] Remote STT error: {resp.status_code} {resp.text[:300]}")
                text = ""
        except Exception as e:
            log.error(f"[STT] Remote STT exception: {e}")
            text = ""

        # Keep recordings for diagnosis
        if not text:
            try:
                os.rename(conv_path, conv_path.replace(".wav", "_result-empty.wav"))
            except Exception:
                pass
        if conv_path != wav_path:
            try: os.remove(conv_path)
            except: pass

        return text

    def _transcribe_local(self, wav_path):
        """Transcribe using local Vosk (fallback)"""
        from vosk import KaldiRecognizer

        conv_path = wav_path
        try:
            with wave.open(wav_path, "rb") as wf:
                sr = wf.getframerate()
                log.info(f"[STT] Input file sample rate: {sr}Hz, channels: {wf.getnchannels()}")
                if sr != 16000 or wf.getnchannels() != 1:
                    conv_path = wav_path.replace(".wav", "_16k.wav")
                    result = subprocess.run(
                        ["ffmpeg", "-y", "-i", wav_path, "-ar", "16000", "-ac", "1",
                         "-acodec", "pcm_s16le", conv_path],
                        capture_output=True, timeout=15
                    )
        except Exception as e:
            log.warning(f"[STT] Wave check failed ({e}), converting anyway")
            conv_path = wav_path.replace(".wav", "_16k.wav")
            result = subprocess.run(
                ["ffmpeg", "-y", "-i", wav_path, "-ar", "16000", "-ac", "1",
                 "-acodec", "pcm_s16le", conv_path],
                capture_output=True, timeout=15
            )

        if not os.path.exists(conv_path):
            log.error(f"[STT] Conversion failed for {wav_path}")
            return ""

        rec = KaldiRecognizer(self.vosk_model, 16000)
        results = []

        try:
            with wave.open(conv_path, "rb") as wf:
                while True:
                    data = wf.readframes(4000)
                    if not data:
                        break
                    if rec.AcceptWaveform(data):
                        res = json.loads(rec.Result())
                        text = res.get("text", "").strip()
                        if text:
                            results.append(text)

            final = json.loads(rec.FinalResult())
            final_text = final.get("text", "").strip()
            if final_text:
                results.append(final_text)
        except Exception as e:
            log.error(f"[STT] Transcription error: {e}")

        text = " ".join(results).strip()
        log.info(f"[STT] Vosk result: '{text}' ({len(results)} segments)")

        # Keep recordings for diagnosis
        if not text:
            try:
                os.rename(conv_path, conv_path.replace(".wav", "_result-empty.wav"))
            except Exception:
                pass
        else:
            try:
                os.rename(conv_path, conv_path.replace(".wav", f"_result-{text[:20].replace(' ', '_')}.wav"))
            except Exception:
                pass
        # Clean up intermediate files
        if conv_path != wav_path:
            try: os.remove(conv_path)
            except: pass

        return text


# ============================================================
# Streaming STT via Vosk WebSocket
# ============================================================
class StreamingVoskSTT:
    """Stream audio to Vosk WebSocket for real-time STT.
    Instead of recording to file and transcribing after silence,
    we stream audio chunks in real-time and get partial/final results."""

    def __init__(self, channel_id, asterisk_channel_name="", peer_channel_name=""):
        self.channel_id = channel_id
        self.asterisk_channel_name = asterisk_channel_name
        self.peer_channel_name = peer_channel_name
        self._ws = None

    def _get_capture_channel(self):
        """Get the PJSIP channel name for audio capture."""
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
        """Stream audio via MixMonitor + file polling, sending chunks to Vosk WS.
        This avoids waiting for the full recording to finish before transcription."""
        
        capture_chan = self.peer_channel_name if self.peer_channel_name else self._get_capture_channel()
        if not capture_chan:
            log.error(f"[STT-Stream] Cannot resolve capture channel for {self.channel_id}")
            return ""

        # Start MixMonitor to capture audio
        rec_name = f"stream_{self.channel_id[:8]}_{int(time.time())}"
        rec_path = f"{REC_DIR}/{rec_name}.wav"
        start_mixmonitor(capture_chan, rec_path)

        await asyncio.sleep(STT_SETTLE_SECS)

        # Connect to Vosk WebSocket
        try:
            async with websockets.connect(VOSK_WS_URL, max_size=None) as ws:
                # Send config
                await ws.send(json.dumps({"type": "config", "sample_rate": 16000}))
                resp = await asyncio.wait_for(ws.recv(), timeout=5)
                log.info(f"[STT-Stream] Vosk WS connected and configured")

                # Poll the recording file and send new audio chunks
                last_offset = 44  # Skip WAV header
                start_time = time.time()
                silence_start = None
                speech_detected = False
                final_text = ""
                partial_text = ""

                while time.time() - start_time < timeout:
                    await asyncio.sleep(0.2)  # Check every 200ms

                    if not os.path.exists(rec_path):
                        continue

                    file_size = os.path.getsize(rec_path)
                    if file_size <= last_offset:
                        # No new data
                        if speech_detected and silence_start is None:
                            silence_start = time.time()
                        elif speech_detected and silence_start and time.time() - silence_start > max_silence:
                            log.info(f"[STT-Stream] Silence after speech, getting final result...")
                            await ws.send(json.dumps({"type": "eof"}))
                            # Wait for final result
                            while True:
                                try:
                                    msg = await asyncio.wait_for(ws.recv(), timeout=5)
                                    data = json.loads(msg)
                                    if data.get("type") == "result":
                                        final_text = data.get("text", "").strip()
                                    elif data.get("type") == "eof_ack":
                                        break
                                except asyncio.TimeoutError:
                                    break
                            break
                        continue

                    # Read new audio data from the file
                    new_data_size = file_size - last_offset
                    if new_data_size > 0:
                        try:
                            with open(rec_path, 'rb') as f:
                                f.seek(last_offset)
                                new_audio = f.read(new_data_size)
                            last_offset = file_size
                        except Exception:
                            continue

                        # Resample 8kHz to 16kHz for Vosk (MixMonitor records at 8kHz)
                        # Use audioop for fast in-process resampling
                        if new_audio and len(new_audio) > 100:
                            try:
                                import audioop
                                # Skip WAV header if this is the first chunk
                                raw_audio = new_audio
                                if last_offset <= 44 + len(new_audio):
                                    # Might contain WAV header, skip it
                                    if raw_audio[:4] == b'RIFF':
                                        raw_audio = raw_audio[44:]  # Skip WAV header
                                # Upsample 8kHz -> 16kHz (2x)
                                resampled, _ = audioop.ratecv(raw_audio, 2, 1, 8000, 16000, None)
                                if resampled:
                                    await ws.send(resampled)
                            except Exception as e:
                                log.warning(f"[STT-Stream] Resample error: {e}")

                            # Check for partial results (non-blocking)
                            try:
                                while True:
                                    msg = await asyncio.wait_for(ws.recv(), timeout=0.1)
                                    data = json.loads(msg)
                                    if data.get("type") == "partial":
                                        partial_text = data.get("text", "").strip()
                                        if partial_text:
                                            log.info(f"[STT-Stream] Partial: '{partial_text}'")
                                            if not speech_detected:
                                                speech_detected = True
                                                silence_start = None
                                    elif data.get("type") == "result":
                                        t = data.get("text", "").strip()
                                        if t:
                                            final_text = t
                                            log.info(f"[STT-Stream] Intermediate result: '{t}'")
                            except asyncio.TimeoutError:
                                pass

                        if new_data_size > 1000:
                            if not speech_detected:
                                speech_detected = True
                                log.info(f"[STT-Stream] Speech detected")
                            silence_start = None

                # Stop MixMonitor
                stop_mixmonitor(capture_chan)

                # If we didn't get final text from eof, use last partial/result
                if not final_text and partial_text:
                    final_text = partial_text

                log.info(f"[STT-Stream] Final result: '{final_text}'")
                return final_text

        except Exception as e:
            log.error(f"[STT-Stream] WebSocket error: {e}")
            stop_mixmonitor(capture_chan)
            return ""


# ============================================================
# LLM Integration
# ============================================================
def ask_llm(user_text, history, scenario="warm-call"):
    """Send user text to LLM and get structured response"""
    system = SYSTEM_PROMPT.format(scenario=scenario)
    messages = [{"role": "system", "content": system}]
    
    # Include last 6 exchanges for context (trimmed to avoid token limits)
    for h in history[-12:]:
        messages.append(h)
    
    messages.append({"role": "user", "content": user_text})
    
    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json",
    }
    
    payload = {
        "model": LLM_MODEL,
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": 300,
    }
    
    try:
        resp = requests.post(LLM_API_URL, json=payload, headers=headers, timeout=15)
        if resp.status_code == 200:
            content = resp.json()["choices"][0]["message"]["content"]
            # Try to parse as JSON
            try:
                # Handle markdown code blocks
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
                log.info(f"[LLM] State: {state}, Reply: {reply}")
                return {
                    "reply": reply,
                    "state": state,
                    "next_state": next_state,
                    "hangup": hangup,
                    "crm_action": crm_action,
                }
            except json.JSONDecodeError:
                # If LLM doesn't return valid JSON, use the raw text as reply
                log.warning(f"[LLM] Non-JSON response: {content[:200]}")
                return {
                    "reply": content.strip()[:200],
                    "state": scenario,
                    "next_state": scenario,
                    "hangup": False,
                    "crm_action": "",
                }
        else:
            log.error(f"[LLM] API error: {resp.status_code} {resp.text[:200]}")
            return {
                "reply": "Извините, перезвоните позже.",
                "state": "error",
                "next_state": "error",
                "hangup": True,
                "crm_action": "",
            }
    except Exception as e:
        log.error(f"[LLM] Exception: {e}")
        return {
            "reply": "",
            "state": "error",
            "next_state": "error",
            "hangup": True,
            "crm_action": "",
        }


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
        log.info("✅ Connected to ARI WebSocket")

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
        if lang:
            params["lang"] = lang
        return await self.api_post(
            f"/channels/{channel_id}/play",
            params=params
        )

    async def play_bridge_sound(self, bridge_id, media, lang=None):
        params = {"media": f"sound:{media}"}
        if lang:
            params["lang"] = lang
        return await self.api_post(
            f"/bridges/{bridge_id}/play",
            params=params
        )

    async def get_channel_var(self, channel_id, variable):
        status, text = await self.api_get(f"/channels/{channel_id}/variable", params={"variable": variable})
        if status == 200:
            try:
                return json.loads(text).get("value", "")
            except Exception:
                return ""
        return ""

    async def list_channels(self):
        status, text = await self.api_get("/channels")
        if status == 200:
            try:
                return json.loads(text)
            except Exception:
                return []
        return []

    async def list_bridges(self):
        status, text = await self.api_get("/bridges")
        if status == 200:
            try:
                return json.loads(text)
            except Exception:
                return []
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
                # Prefer PJSIP channels for MixMonitor capture (better audio quality)
                # PJSIP channels carry actual remote party audio
                if name.startswith('PJSIP/'):
                    candidates.append((0, ch))  # Highest priority
                elif name.endswith(';2'):
                    candidates.append((1, ch))  # Lower priority fallback
            candidates.sort(key=lambda x: x[0])
            chosen = candidates[0][1] if candidates else None
            if chosen:
                self.peer_channel_id = chosen.get("id", "")
                self.peer_channel_name = chosen.get("name", "")
                # Track PJSIP channel separately for MixMonitor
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

            log.info(f"[{self.channel_id[:8]}] Media target refresh: linkedid={self.linkedid} peer_id={self.peer_channel_id} peer_name={self.peer_channel_name} bridge_id={self.bridge_id}")
        except Exception as e:
            log.warning(f"[{self.channel_id[:8]}] Media target refresh failed: {e}")

    async def run(self):
        try:
            log.info(f"[{self.channel_id[:8]}] Call started, scenario={self.scenario}")

            ch_info = await self.client.get_channel_info(self.channel_id)
            initial_state = ch_info.get("state") if ch_info else "unknown"
            log.info(f"[{self.channel_id[:8]}] Initial channel state: {initial_state}")

            if initial_state != "Up":
                log.info(f"[{self.channel_id[:8]}] Waiting for remote answer before TTS...")
                ch_info = await self.client.wait_for_channel_state(self.channel_id, target_state="Up", timeout=40)
                answered_state = ch_info.get("state") if ch_info else "unknown"
                log.info(f"[{self.channel_id[:8]}] Channel state after wait: {answered_state}")
                if answered_state != "Up":
                    log.warning(f"[{self.channel_id[:8]}] Call was not answered, stopping dialog")
                    await self.client.hangup_channel(self.channel_id)
                    return

            # Resolve Asterisk channel name (needed for MixMonitor)
            ch_info = await self.client.get_channel_info(self.channel_id)
            if ch_info:
                self.asterisk_channel_name = ch_info.get("name", "")
                log.info(f"[{self.channel_id[:8]}] Channel name: {self.asterisk_channel_name}")
            else:
                log.warning(f"[{self.channel_id[:8]}] Could not get channel info, will try CLI resolution")

            self.linkedid = await self.client.get_channel_var(self.channel_id, "CHANNEL(linkedid)")
            await self._refresh_media_target()
            if self.bridge_id:
                log.info(f"[{self.channel_id[:8]}] Bridge ID: {self.bridge_id}")
            else:
                log.warning(f"[{self.channel_id[:8]}] No bridge ID on channel; playback will use fallback logic")

            # Init STT
            if STT_MODE == "streaming":
                self.stt = StreamingVoskSTT(self.channel_id, self.asterisk_channel_name, self.pjsip_channel_name or self.peer_channel_name)
            else:
                self.stt = MixMonitorSTT(self.channel_id, self.asterisk_channel_name, self.pjsip_channel_name or self.peer_channel_name)

            while self.turn_count < self.max_turns:
                if not self.active:
                    log.info(f"[{self.channel_id[:8]}] Stop loop: channel already ended")
                    break
                self.turn_count += 1
                log.info(f"[{self.channel_id[:8]}] Turn {self.turn_count}, state={self.current_state}")

                # Generate AI response
                if self.turn_count == 1 and self.greeting_mode != "dialplan-greeting":
                    user_input = f"Начни звонок. Сценарий: {self.scenario}. Номер клиента: {self.caller_number}. State: greeting"
                else:
                    if self.turn_count == 1 and self.greeting_mode == "dialplan-greeting":
                        log.info(f"[{self.channel_id[:8]}] Dialplan greeting already played; switching directly to listen mode")
                    log.info(f"[{self.channel_id[:8]}] Listening to caller...")
                    user_input = await self._listen()
                    if not self.active:
                        log.info(f"[{self.channel_id[:8]}] Stop after listen: channel already ended")
                        break
                    if not user_input.strip():
                        user_input = "[клиент молчит]"
                    log.info(f"[{self.channel_id[:8]}] Caller: '{user_input}'")

                llm_result = ask_llm(user_input, self.history, self.scenario)
                reply_text = llm_result.get("reply", "")
                self.current_state = llm_result.get("next_state", llm_result.get("state", self.current_state))

                self.history.append({"role": "user", "content": user_input})
                self.history.append({"role": "assistant", "content": json.dumps(llm_result, ensure_ascii=False)})

                # TTS and play
                if reply_text and self.active:
                    if self.turn_count == 1 and self.greeting_mode != "dialplan-greeting":
                        sound_name = f"t{self.turn_count}_{self.channel_id[:8]}"
                        media = synthesize(reply_text, sound_name)
                        log.info(f"[{self.channel_id[:8]}] Using static greeting media={media} for first turn")
                    else:
                        sound_name = f"t{self.turn_count}_{self.channel_id[:8]}"
                        media = synthesize(reply_text, sound_name)
                    if media:
                        ch_info = await self.client.get_channel_info(self.channel_id)
                        if not ch_info or ch_info.get('state') == 'Destroyed':
                            log.info(f"[{self.channel_id[:8]}] Skip playback: channel no longer active")
                            self.active = False
                            break
                        if self.greeting_mode == "dialplan-greeting":
                            await self._refresh_media_target()
                        if self.greeting_mode == "dialplan-greeting" and self.bridge_id:
                            status, resp = await self.client.play_bridge_sound(self.bridge_id, media)
                            log.info(f"[{self.channel_id[:8]}] Bridge playback response: status={status} body={resp[:300]} media={media} bridge={self.bridge_id} peer={self.peer_channel_name}")
                            if status >= 400 and self.peer_channel_id:
                                p_status, p_resp = await self.client.play_sound(self.peer_channel_id, media)
                                log.info(f"[{self.channel_id[:8]}] Peer fallback playback response: status={p_status} body={p_resp[:300]} media={media} peer_id={self.peer_channel_id} peer={self.peer_channel_name}")
                                status, resp = p_status, p_resp
                        elif self.greeting_mode == "dialplan-greeting" and self.peer_channel_id:
                            status, resp = await self.client.play_sound(self.peer_channel_id, media)
                            log.info(f"[{self.channel_id[:8]}] Peer channel playback response: status={status} body={resp[:300]} media={media} peer_id={self.peer_channel_id} peer={self.peer_channel_name}")
                        else:
                            status, resp = await self.client.play_sound(self.channel_id, media)
                            log.info(f"[{self.channel_id[:8]}] Playback response: status={status} body={resp[:300]} media={media}")
                        dur = get_media_duration(media) + 1.5
                        log.info(f"[{self.channel_id[:8]}] Waiting {dur:.1f}s for media playback to finish")
                        await asyncio.sleep(dur)

                if llm_result.get("hangup") or self.current_state in ("close", "finished"):
                    log.info(f"[{self.channel_id[:8]}] Call ending, state={self.current_state}")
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
            # Refresh peer info before each listen
            await self._refresh_media_target()
            capture_name = self.pjsip_channel_name or self.peer_channel_name
            if capture_name:
                self.stt.peer_channel_name = capture_name
                log.info(f"[{self.channel_id[:8]}] STT peer updated: {self.peer_channel_name}")
            return await self.stt.listen(timeout=STT_TIMEOUT, max_silence=STT_MAX_SILENCE)
        except Exception as e:
            log.error(f"[{self.channel_id[:8]}] Listen error: {e}")
            return ""


# ============================================================
# Main
# ============================================================
async def main():
    log.info("Starting ARI AI Sales Agent v4.0...")
    client = ARIClient()
    await client.connect()
    log.info("✅ Agent v4.0 ready. Waiting for calls...")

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
                greeting_mode = args[1] if len(args) >= 2 and args[1] else chvars.get("GREETING_MODE", "ari")
                log.info(f"📞 New call: {ch_id[:8]} from {caller}, scenario={scenario}, greeting_mode={greeting_mode}")
                handler = CallHandler(client, ch_id, scenario=scenario, caller_number=caller, greeting_mode=greeting_mode)
                active_calls[ch_id] = handler
                asyncio.create_task(handler.run())

            elif etype == "StasisEnd":
                log.info(f"📞 Call ended: {ch_id[:8]}")
                handler = active_calls.get(ch_id)
                if handler:
                    handler.mark_ended()
                active_calls.pop(ch_id, None)

            elif etype == "ChannelHangupRequest":
                log.info(f"📞 Hangup: {ch_id[:8]}")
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

