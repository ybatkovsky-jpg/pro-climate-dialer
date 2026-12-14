#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy telephony route disabled; use middleware ESL or authorized v8 staging")

import os
import sys
import time
import json
import wave
import logging
import subprocess

PIPER_BIN = "/opt/piper/piper/piper/piper"
PIPER_VOICE = "/opt/piper/voices/irina.onnx"
PIPER_LIB = "/opt/piper/piper/piper"
VOSK_MODEL_PATH = "/opt/vosk-models/vosk-model-small-ru-0.22"

LLM_API_URL = os.getenv("LLM_API_URL", "https://openrouter.ai/api/v1/chat/completions")
LLM_API_KEY = os.getenv("LLM_API_KEY") or os.getenv("OPENROUTER_API_KEY") or ""
LLM_MODEL = os.getenv("LLM_MODEL", "openai/gpt-4o-mini")

SOUNDS_DIR = "/var/lib/asterisk/sounds/custom"
TMP_DIR = "/tmp/ai-caller"
REC_DIR = "/var/spool/asterisk/monitor"
LOG_PATH = "/var/log/proklimat-agi-dialog.log"

STT_TIMEOUT = int(os.getenv("STT_TIMEOUT", "12"))
STT_MAX_SILENCE = float(os.getenv("STT_MAX_SILENCE", "3.0"))
STT_SETTLE_SECS = float(os.getenv("STT_SETTLE_SECS", "0.6"))
MAX_TURNS = int(os.getenv("PK_MAX_TURNS", "12"))

os.makedirs(TMP_DIR, exist_ok=True)
os.makedirs(SOUNDS_DIR, exist_ok=True)
os.makedirs(REC_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[logging.FileHandler(LOG_PATH), logging.StreamHandler(sys.stderr)]
)
log = logging.getLogger("proklimat-agi")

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


def read_agi_env():
    env = {}
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            break
        if ':' in line:
            k, v = line.split(':', 1)
            env[k.strip()] = v.strip()
    return env


def agi_cmd(cmd: str):
    sys.stdout.write(cmd + "\n")
    sys.stdout.flush()
    return sys.stdin.readline().strip()


def verbose(msg: str, level: int = 1):
    safe = msg.replace('"', "'").replace("\n", " ")[:500]
    try:
        agi_cmd(f'VERBOSE "{safe}" {level}')
    except Exception:
        pass


def set_variable(name: str, value: str):
    safe = str(value).replace('"', "'")
    return agi_cmd(f'SET VARIABLE {name} "{safe}"')


def hangup():
    return agi_cmd('HANGUP')


def exec_app(app: str, args: str = ""):
    if args:
        return agi_cmd(f'EXEC {app} "{args}"')
    return agi_cmd(f'EXEC {app}')


def stream_file(media_stem: str):
    resp = agi_cmd(f'STREAM FILE {media_stem} ""')
    if 'result=-1' in resp:
        verbose(f'STREAM FILE failed for {media_stem}, fallback to Playback', 1)
        resp = exec_app('Playback', media_stem)
    return resp


def asterisk_cli(cmd):
    result = subprocess.run(['asterisk', '-rx', cmd], capture_output=True, timeout=10)
    return result.stdout.decode('utf-8', errors='replace').strip()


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

    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1', '-acodec', 'pcm_s16le', out_wav], capture_output=True, timeout=15)
    stem = os.path.join(SOUNDS_DIR, sound_name)
    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1', '-f', 'mulaw', f'{stem}.ulaw'], capture_output=True, timeout=15)
    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1', '-f', 'alaw', f'{stem}.alaw'], capture_output=True, timeout=15)
    subprocess.run(['ffmpeg', '-y', '-i', tmp_wav, '-ar', '16000', '-ac', '1', '-f', 's16le', f'{stem}.sln16'], capture_output=True, timeout=15)

    if not os.path.exists(out_wav):
        log.error(f"TTS output file not created: {out_wav}")
        return ""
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
        for f in [out_wav, f'{stem}.ulaw', f'{stem}.alaw', f'{stem}.sln16']:
            try:
                os.chown(f, uid, gid)
            except Exception:
                pass
    except Exception:
        pass

    log.info(f"TTS: {out_wav} ({os.path.getsize(out_wav)} bytes)")
    return f"custom/{sound_name}"


def ask_llm(user_text, history, scenario="warm-call"):
    import requests
    system = SYSTEM_PROMPT.format(scenario=scenario)
    messages = [{"role": "system", "content": system}] + history + [{"role": "user", "content": user_text}]
    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json",
        "X-Title": "ProKlimat AGI Bot",
    }
    payload = {
        "model": LLM_MODEL,
        "messages": messages,
        "max_tokens": 200,
        "temperature": 0.7,
    }
    try:
        r = requests.post(LLM_API_URL, headers=headers, json=payload, timeout=20)
        r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"].strip()
        if "```json" in content:
            content = content.split("```json")[1].split("```")[0].strip()
        elif "```" in content:
            content = content.split("```")[1].split("```")[0].strip()
        result = json.loads(content)
        log.info(f"[LLM] State: {result.get('state')}, Reply: {result.get('reply', '')[:80]}")
        return result
    except json.JSONDecodeError:
        log.warning(f"[LLM] JSON parse failed: {content[:200] if 'content' in locals() else 'no content'}")
        return {"state": "unknown", "reply": "Перезвоните нам: 8-4212-92-98-76.", "crm_action": "", "next_state": "close", "hangup": False}
    except Exception as e:
        log.error(f"[LLM] Error: {e}")
        if "402" in str(e) or "Payment" in str(e):
            return "Здравствуйте! Компания Про Климат, чем могу помочь?"
        return {"state": "error", "reply": "Произошёл сбой соединения. Если удобно, перезвоните нам: 8-4212-92-98-76.", "crm_action": "llm_error_fallback", "next_state": "close", "hangup": False}


def normalize_user_text(text: str) -> str:
    text = (text or '').strip()
    return text if text else '[клиент молчит]'


class MixMonitorSTT:
    def __init__(self, asterisk_channel_name: str, call_id: str):
        self.asterisk_channel_name = asterisk_channel_name
        self.call_id = call_id
        self.vosk_model = None

    def _load_vosk(self):
        if self.vosk_model is None:
            from vosk import Model
            self.vosk_model = Model(VOSK_MODEL_PATH)
            log.info('[STT] Vosk model loaded')

    def listen(self, timeout=STT_TIMEOUT, max_silence=STT_MAX_SILENCE) -> str:
        self._load_vosk()
        rec_name = f"stt_{self.call_id.split('.')[0][:8]}_{int(time.time())}"
        rec_path = f"{REC_DIR}/{rec_name}.wav"
        cmd = f'mixmonitor start {self.asterisk_channel_name} {rec_path} b'
        out = asterisk_cli(cmd)
        log.info(f'[MixMonitor] Start: {cmd} -> {out}')
        time.sleep(STT_SETTLE_SECS)

        start_time = time.time()
        last_size = 0
        silence_start = None
        speech_detected = False

        while time.time() - start_time < timeout:
            time.sleep(0.5)
            if not os.path.exists(rec_path):
                continue
            current_size = os.path.getsize(rec_path)
            if current_size > 1000:
                speech_detected = True
                if current_size > last_size + 500:
                    silence_start = None
                    last_size = current_size
                else:
                    if silence_start is None:
                        silence_start = time.time()
                    elif time.time() - silence_start > max_silence:
                        log.info(f'[STT] Silence detected after {time.time()-start_time:.1f}s')
                        break
            else:
                last_size = current_size

        stop_cmd = f'mixmonitor stop {self.asterisk_channel_name}'
        out = asterisk_cli(stop_cmd)
        log.info(f'[MixMonitor] Stop: {stop_cmd} -> {out}')
        time.sleep(0.5)

        if not os.path.exists(rec_path):
            log.warning(f'[STT] No recording at {rec_path}')
            return ''
        file_size = os.path.getsize(rec_path)
        log.info(f'[STT] Recording: {rec_path} ({file_size} bytes, speech={speech_detected})')
        if file_size < 1000:
            return ''
        return self._transcribe(rec_path)

    def _transcribe(self, wav_path):
        from vosk import KaldiRecognizer
        conv_path = wav_path.replace('.wav', '_16k.wav')
        subprocess.run(['ffmpeg', '-y', '-i', wav_path, '-ar', '16000', '-ac', '1', '-acodec', 'pcm_s16le', conv_path], capture_output=True, timeout=15)
        if not os.path.exists(conv_path):
            log.error(f'[STT] ffmpeg conversion failed for {wav_path}')
            return ''
        rec = KaldiRecognizer(self.vosk_model, 16000)
        results = []
        try:
            with wave.open(conv_path, 'rb') as wf:
                while True:
                    data = wf.readframes(4000)
                    if not data:
                        break
                    if rec.AcceptWaveform(data):
                        res = json.loads(rec.Result())
                        txt = res.get('text', '').strip()
                        if txt:
                            results.append(txt)
            final = json.loads(rec.FinalResult())
            final_text = final.get('text', '').strip()
            if final_text:
                results.append(final_text)
        except Exception as e:
            log.error(f'[STT] Transcription error: {e}')
        text = ' '.join(results).strip()
        try:
            os.remove(conv_path)
        except Exception:
            pass
        try:
            diag_name = wav_path.replace('.wav', f'_result-{text[:30].replace(" ", "_") or "empty"}.wav')
            os.rename(wav_path, diag_name)
            log.info(f'[STT] Kept recording: {diag_name}')
        except Exception as e:
            log.warning(f'[STT] Could not rename recording: {e}')
        log.info(f"[STT] Result: '{text}'")
        return text


def play_media(media: str):
    stem = media.replace('sound:', '')
    resp = stream_file(stem)
    log.info(f'[PLAY] media={media} resp={resp}')
    return resp


def run_dialog(env):
    phone = env.get('agi_arg_1') or env.get('agi_extension') or ''
    scenario = env.get('agi_arg_2') or 'warm-call'
    max_turns = int(env.get('agi_arg_3') or MAX_TURNS)
    channel_name = env.get('agi_channel', '')
    uniqueid = env.get('agi_uniqueid', f'unknown-{int(time.time())}')

    history = []
    current_state = 'greeting'
    stt = MixMonitorSTT(channel_name, uniqueid)

    log.info(f'AGI start uniqueid={uniqueid} channel={channel_name} phone={phone} scenario={scenario} max_turns={max_turns}')
    verbose(f'PK AGI start phone={phone} scenario={scenario}', 1)
    set_variable('PK_AGI_MODE', 'dialplan-owned')

    turn_count = 0
    while turn_count < max_turns:
        turn_count += 1
        log.info(f'[TURN] turn={turn_count} state={current_state}')
        if turn_count == 1:
            user_input = f'Начни звонок. Сценарий: {scenario}. Номер клиента: {phone}. State: greeting'
        else:
            user_input = normalize_user_text(stt.listen(timeout=STT_TIMEOUT, max_silence=STT_MAX_SILENCE))
        log.info(f'[TURN] user_input={user_input[:200]}')
        llm_result = ask_llm(user_input, history, scenario)
        reply_text = (llm_result.get('reply') or '').strip()
        current_state = llm_result.get('next_state', llm_result.get('state', current_state))
        history.append({'role': 'user', 'content': user_input})
        history.append({'role': 'assistant', 'content': json.dumps(llm_result, ensure_ascii=False)})
        set_variable('PK_LAST_STATE', current_state)
        set_variable('PK_LAST_CRM_ACTION', llm_result.get('crm_action', ''))

        if reply_text:
            sound_name = f't{turn_count}_{uniqueid.split(".")[0][:8]}'
            media = synthesize(reply_text, sound_name)
            if media:
                play_media(media)
        if llm_result.get('hangup') or current_state in ('close', 'finished'):
            log.info(f'[TURN] ending on state={current_state}')
            break

    log.info(f'AGI end uniqueid={uniqueid} turns={turn_count} final_state={current_state}')
    return 0


def main():
    env = read_agi_env()
    try:
        log.info(f'AGI env: {json.dumps(env, ensure_ascii=False)}')
    except Exception:
        pass
    try:
        run_dialog(env)
    except Exception as e:
        log.exception(f'AGI fatal error: {e}')
        try:
            verbose(f'PK AGI fatal error: {e}', 1)
        except Exception:
            pass
        try:
            exec_app('Playback', 'custom/irina_greeting')
        except Exception:
            pass
    finally:
        try:
            hangup()
        except Exception:
            pass


if __name__ == '__main__':
    main()
