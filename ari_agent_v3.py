#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy Asterisk/ARI/AMI route disabled; use middleware ESL")

"""ARI AI Sales Agent v3.1 — Про Климат
Real-time STT via ARI Snoop + Vosk, DialogManager + Piper TTS
"""

import asyncio, json, subprocess, tempfile, os, sys, signal, logging, time, wave, struct
import aiohttp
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

LLM_API_URL = "https://routerai.ru/api/v1/chat/completions"
LLM_API_KEY = ""
LLM_MODEL = "qwen/qwen3-30b-a3b-instruct-2507"

SOUNDS_DIR = "/var/lib/asterisk/sounds/custom"
TMP_DIR = "/tmp/ai-caller"

os.makedirs(TMP_DIR, exist_ok=True)
os.makedirs(SOUNDS_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler('/var/log/ari-agent.log')
    ]
)
log = logging.getLogger("ari-agent-v3")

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

    os.chmod(out_wav, 0o644)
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


# ============================================================
# STT: Real-time via Snoop + Vosk
# ============================================================
class RealtimeSTT:
    """Listen to caller via ARI Snoop channel, stream to Vosk"""

    def __init__(self, client, channel_id):
        self.client = client
        self.channel_id = channel_id
        self.snoop_id = None
        self.vosk_model = None
        self.vosk_rec = None
        self.is_listening = False
        self._ws = None

    async def start(self):
        """Start snoop + Vosk"""
        from vosk import Model, KaldiRecognizer
        self.vosk_model = Model(VOSK_MODEL_PATH)
        self.vosk_rec = KaldiRecognizer(self.vosk_model, 8000)

        # Create snoop channel
        status, text = await self.client.api_post(
            f"/channels/snoop/{self.channel_id}",
            params={"app": APP_NAME, "spy": "in", "whisper": "out"}
        )
        if status == 200:
            data = json.loads(text)
            self.snoop_id = data.get("id")
            log.info(f"[STT] Snoop started: {self.snoop_id}")
            self.is_listening = True
        else:
            log.error(f"[STT] Snoop failed: {status} {text[:200]}")

    async def listen(self, timeout=15) -> str:
        """Listen for speech for up to `timeout` seconds. Returns transcript."""
        if not self.snoop_id:
            return ""

        from vosk import KaldiRecognizer
        rec = KaldiRecognizer(self.vosk_model, 8000)
        results = []
        silence_time = 0
        start = time.time()

        # Connect to snoop channel's WebSocket for audio
        # Actually, use external recording approach: 
        # Start MixMonitor on the channel, then transcribe
        rec_name = f"stt_{self.channel_id[:8]}_{int(time.time())}"
        rec_path = f"{TMP_DIR}/{rec_name}.wav"

        # Use Asterisk MixMonitor via CLI
        cli_cmd = f"channel originate Local/{self.channel_id}@stt-record extension {rec_name}@stt-save"
        
        # Simpler approach: use channel recording via ARI with the correct format
        status, text = await self.client.api_post(
            f"/channels/{self.channel_id}/record",
            params={
                "name": rec_name,
                "format": "wav",
                "maxDurationSeconds": str(timeout),
                "maxSilenceSeconds": "5",
                "ifExists": "overwrite",
                "beep": "false",
            }
        )
        log.info(f"[STT] Recording: {status}")

        # Wait for recording
        await asyncio.sleep(min(timeout, 10))

        # Try multiple paths
        for p in [
            f"/var/spool/asterisk/recording/{rec_name}.wav",
            f"{TMP_DIR}/{rec_name}.wav",
            f"/var/spool/asterisk/{rec_name}.wav",
        ]:
            if os.path.exists(p):
                return self._transcribe(p)

        # Also check recent files
        import glob
        recent = sorted(glob.glob("/var/spool/asterisk/**/*.wav"), key=os.path.getmtime, reverse=True)
        for f in recent[:5]:
            if time.time() - os.path.getmtime(f) < 30:
                return self._transcribe(f)

        log.warning("[STT] No recording found")
        return ""

    def _transcribe(self, wav_path):
        from vosk import KaldiRecognizer
        import json as j

        # Convert to 16kHz mono for Vosk
        conv_path = wav_path.replace(".wav", "_16k.wav")
        subprocess.run(
            ['ffmpeg', '-y', '-i', wav_path, '-ar', '16000', '-ac', '1',
             '-acodec', 'pcm_s16le', conv_path],
            capture_output=True, timeout=15
        )

        rec = KaldiRecognizer(self.vosk_model, 16000)
        results = []

        with wave.open(conv_path, 'rb') as wf:
            while True:
                data = wf.readframes(4000)
                if not data:
                    break
                if rec.AcceptWaveform(data):
                    res = j.loads(rec.Result())
                    results.append(res.get("text", ""))

        final = j.loads(rec.FinalResult())
        results.append(final.get("text", ""))

        text = " ".join(r for r in results if r).strip()
        log.info(f"[STT] Transcribed: '{text}'")
        return text

    async def stop(self):
        self.is_listening = False
        if self.snoop_id:
            try:
                await self.client.api_delete(f"/channels/{self.snoop_id}")
            except Exception:
                pass


# ============================================================
# LLM: DialogManager
# ============================================================
def ask_llm(user_text, history, scenario="warm-call"):
    system = SYSTEM_PROMPT.format(scenario=scenario)
    messages = [{"role": "system", "content": system}] + history + [{"role": "user", "content": user_text}]

    import requests
    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://climatepro.su",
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
        log.warning(f"[LLM] JSON parse failed")
        return {"state": "unknown", "reply": content if 'content' in dir() else "Перезвоните нам: 8-4212-92-98-76.", "crm_action": "", "next_state": "close", "hangup": False}
    except Exception as e:
        log.error(f"[LLM] Error: {e}")
        return {"state": "error", "reply": "Перезвоните нам: 8-4212-92-98-76.", "crm_action": "", "next_state": "close", "hangup": True}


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

    async def answer_channel(self, channel_id):
        return await self.api_post(f"/channels/{channel_id}/answer")

    async def play_sound(self, channel_id, media, lang="ru"):
        return await self.api_post(
            f"/channels/{channel_id}/play",
            params={"media": f"sound:{media}", "lang": lang}
        )

    async def hangup_channel(self, channel_id):
        return await self.api_delete(f"/channels/{channel_id}")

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
    def __init__(self, client, channel_id, scenario="warm-call", caller_number=""):
        self.client = client
        self.channel_id = channel_id
        self.scenario = scenario
        self.caller_number = caller_number
        self.history = []
        self.current_state = "greeting"
        self.turn_count = 0
        self.max_turns = 15
        self.stt = None

    async def run(self):
        try:
            log.info(f"[{self.channel_id[:8]}] Call started, scenario={self.scenario}")
            await self.client.answer_channel(self.channel_id)
            await asyncio.sleep(0.3)

            # Init STT
            self.stt = RealtimeSTT(self.client, self.channel_id)

            while self.turn_count < self.max_turns:
                self.turn_count += 1
                log.info(f"[{self.channel_id[:8]}] Turn {self.turn_count}, state={self.current_state}")

                # Generate AI response
                if self.turn_count == 1:
                    user_input = f"Начни звонок. Сценарий: {self.scenario}. Номер клиента: {self.caller_number}. State: greeting"
                else:
                    log.info(f"[{self.channel_id[:8]}] Listening...")
                    user_input = await self._listen()
                    if not user_input.strip():
                        user_input = "[клиент молчит]"
                    log.info(f"[{self.channel_id[:8]}] Caller: '{user_input}'")

                llm_result = ask_llm(user_input, self.history, self.scenario)
                reply_text = llm_result.get("reply", "")
                self.current_state = llm_result.get("next_state", llm_result.get("state", self.current_state))

                self.history.append({"role": "user", "content": user_input})
                self.history.append({"role": "assistant", "content": json.dumps(llm_result, ensure_ascii=False)})

                # TTS and play
                if reply_text:
                    sound_name = f"t{self.turn_count}_{self.channel_id[:8]}"
                    media = synthesize(reply_text, sound_name)
                    if media:
                        await self.client.play_sound(self.channel_id, media)
                        wav_path = os.path.join(SOUNDS_DIR, f"{sound_name}.wav")
                        dur = get_wav_duration(wav_path) + 1.5
                        await asyncio.sleep(dur)

                if llm_result.get("hangup") or self.current_state == "close":
                    log.info(f"[{self.channel_id[:8]}] Call ending")
                    break

            await self.client.hangup_channel(self.channel_id)
            log.info(f"[{self.channel_id[:8]}] Call ended, {self.turn_count} turns")

        except Exception as e:
            log.error(f"[{self.channel_id[:8]}] Error: {e}")
            try: await self.client.hangup_channel(self.channel_id)
            except: pass

    async def _listen(self):
        try:
            return await self.stt.listen(timeout=15)
        except Exception as e:
            log.error(f"[{self.channel_id[:8]}] Listen error: {e}")
            return ""


# ============================================================
# Main
# ============================================================
async def main():
    log.info("Starting ARI AI Sales Agent v3.1...")
    client = ARIClient()
    await client.connect()
    log.info("✅ Agent v3.1 ready. Waiting for calls...")

    try:
        async for event in client.listen_events():
            etype = event.get("type", "")
            ch = event.get("channel", {})
            ch_id = ch.get("id", "unknown")
            caller = ch.get("caller", {}).get("number", "")

            if etype == "StasisStart":
                # AI handles OUTBOUND only
                scenario = ch.get("channelvars", {}).get("SCENARIO", "warm-call")
                log.info(f"📞 New call: {ch_id[:8]} from {caller}, scenario={scenario}")
                handler = CallHandler(client, ch_id, scenario=scenario, caller_number=caller)
                active_calls[ch_id] = handler
                asyncio.create_task(handler.run())

            elif etype == "StasisEnd":
                log.info(f"📞 Call ended: {ch_id[:8]}")
                active_calls.pop(ch_id, None)

            elif etype == "ChannelHangupRequest":
                log.info(f"📞 Hangup: {ch_id[:8]}")

            elif etype == "RecordingFinished":
                rec = event.get("recording", {})
                log.info(f"🎙️ Recording done: {rec.get('name', '?')}")

    except Exception as e:
        log.error(f"Main loop error: {e}")
    finally:
        await client.close()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Shutting down.")
