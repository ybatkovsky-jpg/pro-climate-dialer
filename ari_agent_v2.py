#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy Asterisk/ARI/AMI route disabled; use middleware ESL")

"""ARI AI Sales Agent v2 — Про Климат
Outbound call agent: originates calls, plays greeting, listens, responds.
Uses: Asterisk ARI + Piper TTS + Vosk STT + OpenRouter LLM
"""

import asyncio, json, subprocess, tempfile, os, sys, signal, logging, time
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

LLM_API_URL = "https://openrouter.ai/api/v1/chat/completions"
LLM_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
LLM_MODEL = "nvidia/nemotron-3-super-120b-a12b:free"

# Sounds directory
SOUNDS_DIR = "/var/lib/asterisk/sounds/custom"
TMP_DIR = "/tmp/ai-caller"

# Ensure dirs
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
log = logging.getLogger("ari-agent")

# Active calls tracking
active_calls = {}

SYSTEM_PROMPT = """Ты — Ирина, вежливый продавец-консультант компании «Про Климат» (Хабаровск).
Компания занимается кондиционированием, вентиляцией, отоплением и тепловыми насосами Aokol.
Правила:
- Отвечай кратко, 1-2 предложения
- Дружелюбный, но профессиональный тон
- Если не знаешь точный ответ — предлагай перезвонить
- Телефон: 8(4212) 92-98-76, сайт: climatepro.su
- Адрес: пер. Дежнева 18А, оф. 106"""


def synthesize(text: str, sound_name: str) -> str:
    """Synthesize speech via Piper → 8kHz WAV for Asterisk"""
    tmp_wav = os.path.join(TMP_DIR, f"{sound_name}_raw.wav")
    out_wav = os.path.join(SOUNDS_DIR, f"{sound_name}.wav")

    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = PIPER_LIB

    proc = subprocess.run(
        [PIPER_BIN, "--model", PIPER_VOICE, "--output_file", tmp_wav],
        input=text.encode('utf-8'),
        env=env,
        capture_output=True,
        timeout=30,
    )
    if proc.returncode != 0:
        log.error(f"Piper error: {proc.stderr.decode()}")
        return ""

    # Convert to 8kHz mono 16-bit WAV (Asterisk native)
    proc2 = subprocess.run(
        ['ffmpeg', '-y', '-i', tmp_wav, '-ar', '8000', '-ac', '1', '-acodec', 'pcm_s16le', out_wav],
        capture_output=True, timeout=15
    )
    if proc2.returncode != 0:
        log.error(f"ffmpeg error: {proc2.stderr.decode()}")
        return ""

    # Set permissions
    os.chmod(out_wav, 0o644)
    try:
        import pwd
        uid = pwd.getpwnam('asterisk').pw_uid
        import grp
        gid = grp.getgrnam('asterisk').gr_gid
        os.chown(out_wav, uid, gid)
    except Exception:
        pass

    log.info(f"Synthesized: {out_wav} ({os.path.getsize(out_wav)} bytes)")
    return f"custom/{sound_name}"


def ask_llm(user_text: str, history: list) -> str:
    """Ask LLM for response"""
    messages = [{"role": "system", "content": SYSTEM_PROMPT}] + history + [{"role": "user", "content": user_text}]
    headers = {
        "Authorization": f"Bearer {LLM_API_KEY}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://climatepro.su",
    }
    payload = {
        "model": LLM_MODEL,
        "messages": messages,
        "max_tokens": 150,
        "temperature": 0.7,
    }
    try:
        import requests
        r = requests.post(LLM_API_URL, headers=headers, json=payload, timeout=15)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:
        log.error(f"LLM error: {e}")
        return "Извините, перезвоните нам по номеру 8-4212-92-98-76."




def get_wav_duration(path: str) -> float:
    """Get duration of WAV file in seconds"""
    try:
        import wave
        with wave.open(path, 'r') as w:
            frames = w.getnframes()
            rate = w.getframerate()
            return frames / float(rate)
    except Exception:
        return 10.0  # fallback

class ARIClient:
    """ARI WebSocket client with REST API helpers"""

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
        if self.ws:
            await self.ws.close()
        if self.session:
            await self.session.close()

    async def api_post(self, path, **kwargs):
        url = f"{self.base_url}/ari{path}"
        async with self.session.post(url, auth=self.auth, **kwargs) as resp:
            text = await resp.text()
            log.info(f"POST {path} → {resp.status}")
            return resp.status, text

    async def api_delete(self, path, **kwargs):
        url = f"{self.base_url}/ari{path}"
        async with self.session.delete(url, auth=self.auth, **kwargs) as resp:
            text = await resp.text()
            return resp.status, text

    async def answer_channel(self, channel_id):
        return await self.api_post(f"/channels/{channel_id}/answer")

    async def play_sound(self, channel_id, media, lang="ru"):
        """Play a sound on a channel. media like 'custom/greeting'"""
        return await self.api_post(
            f"/channels/{channel_id}/play",
            params={"media": f"sound:{media}", "lang": lang}
        )

    async def hangup_channel(self, channel_id):
        return await self.api_delete(f"/channels/{channel_id}")

    async def originate(self, endpoint, caller_id=os.getenv("CALLER_ID", ""), timeout=30):
        """Originate an outbound call via ARI"""
        return await self.api_post(
            "/channels",
            params={
                "endpoint": endpoint,
                "app": APP_NAME,
                "callerId": caller_id,
                "timeout": timeout,
            }
        )

    async def listen_events(self):
        async for msg in self.ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                yield json.loads(msg.data)
            elif msg.type == aiohttp.WSMsgType.ERROR:
                log.error(f"WebSocket error: {self.ws.exception()}")
                break


class CallHandler:
    """Handles a single call lifecycle"""

    def __init__(self, client: ARIClient, channel_id: str):
        self.client = client
        self.channel_id = channel_id
        self.history = []
        self.playback_id = None
        self.state = "created"  # created, greeting, listening, responding, ending

    async def run(self):
        """Main call handler"""
        try:
            log.info(f"[{self.channel_id[:8]}] Call started, state={self.state}")

            # Answer the channel
            status, _ = await self.client.answer_channel(self.channel_id)
            log.info(f"[{self.channel_id[:8]}] Answer: {status}")

            await asyncio.sleep(0.5)

            # Play greeting
            self.state = "greeting"
            greeting_text = "Здравствуйте! Меня зовут Ирина, компания Про Климат, Хабаровск. Скоро лето — время подготовить кондиционеры к жаре! Мы предлагаем профессиональное обслуживание кондиционеров: чистка фильтров и теплообменника, заправка фреоном, диагностика и ремонт. Стоимость обслуживания от трёх тысяч рублей. Хотите записаться на удобное время?"
            media_name = synthesize(greeting_text, f"greeting_{self.channel_id[:8]}")
            if media_name:
                status, text = await self.client.play_sound(self.channel_id, media_name)
                log.info(f"[{self.channel_id[:8]}] Play greeting: {status} {text[:200]}")

            # Wait for greeting to actually finish playing
            greeting_wav = os.path.join(SOUNDS_DIR, f"greeting_{self.channel_id[:8]}.wav")
            greeting_dur = get_wav_duration(greeting_wav) + 2  # +2s buffer
            log.info(f"[{self.channel_id[:8]}] Waiting {greeting_dur:.1f}s for greeting playback")
            await asyncio.sleep(greeting_dur)

            # For MVP: play follow-up and hangup
            # In full version: this is where Vosk listening + LLM loop goes
            self.state = "ending"
            goodbye_text = "Подумайте! Запись по телефону 8-4212-92-98-76 или на сайте климатпро точка су. Хорошего дня!"
            media_name = synthesize(goodbye_text, f"goodbye_{self.channel_id[:8]}")
            if media_name:
                status, text = await self.client.play_sound(self.channel_id, media_name)
                log.info(f"[{self.channel_id[:8]}] Play goodbye: {status} {text[:200]}")

            goodbye_wav = os.path.join(SOUNDS_DIR, f"goodbye_{self.channel_id[:8]}.wav")
            goodbye_dur = get_wav_duration(goodbye_wav) + 2
            log.info(f"[{self.channel_id[:8]}] Waiting {goodbye_dur:.1f}s for goodbye playback")
            await asyncio.sleep(goodbye_dur)

            # Hangup
            await self.client.hangup_channel(self.channel_id)
            log.info(f"[{self.channel_id[:8]}] Call ended normally")

        except Exception as e:
            log.error(f"[{self.channel_id[:8]}] Error: {e}")
            try:
                await self.client.hangup_channel(self.channel_id)
            except Exception:
                pass


async def main():
    log.info("Starting ARI AI Sales Agent v2...")

    client = ARIClient()
    await client.connect()

    log.info("✅ Agent ready. Waiting for calls...")

    try:
        async for event in client.listen_events():
            event_type = event.get("type", "")
            channel = event.get("channel", {})
            channel_id = channel.get("id", "unknown")

            if event_type == "StasisStart":
                log.info(f"📞 New call: {channel_id[:8]} (from {channel.get('caller', {}).get('number', '?')})")
                handler = CallHandler(client, channel_id)
                active_calls[channel_id] = handler
                asyncio.create_task(handler.run())

            elif event_type == "StasisEnd":
                log.info(f"📞 Call ended: {channel_id[:8]}")
                if channel_id in active_calls:
                    del active_calls[channel_id]

            elif event_type == "PlaybackFinished":
                playback = event.get("playback", {})
                log.info(f"🔊 Playback finished: {playback.get('id', '?')}")

            elif event_type == "ChannelHangupRequest":
                log.info(f"📞 Hangup request: {channel_id[:8]}")

            elif event_type == "ChannelStateChange":
                state = channel.get("state", "?")
                log.info(f"📋 Channel {channel_id[:8]} state: {state}")

    except Exception as e:
        log.error(f"Main loop error: {e}")
    finally:
        await client.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Shutting down.")
