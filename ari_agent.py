#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy Asterisk/ARI/AMI route disabled; use middleware ESL")

"""ARI AI Sales Agent — Про Климат
Connects to Asterisk via ARI WebSocket, handles calls with Vosk STT + LLM + Piper TTS
"""

import asyncio, json, subprocess, tempfile, os, sys, signal, logging, requests
import aiohttp
from vosk import Model, KaldiRecognizer

# --- Config ---
ARI_HOST = "127.0.0.1"
ARI_PORT = 8088
ARI_USER = "ai-user"
ARI_PASS = ""
APP_NAME = "ai-sales-agent"

VOSK_MODEL_PATH = "/opt/vosk-models/vosk-model-small-ru-0.22"
PIPER_PATH = "/opt/piper/piper/piper"
PIPER_VOICE = "/opt/piper/voices/irina"
PIPER_LIB = "/opt/piper/piper"

LLM_API_URL = "https://openrouter.ai/api/v1/chat/completions"
LLM_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")
LLM_MODEL = "nvidia/nemotron-3-super-120b-a12b:free"

WELCOME_TEXT = "Здравствуйте! Вы позвонили в Про Климат. Чем могу помочь?"

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger("ari-agent")

log.info("Loading Vosk model...")
vosk_model = Model(VOSK_MODEL_PATH)
log.info("Vosk model loaded.")


def synthesize(text: str) -> str:
    """Synthesize speech via Piper, return path to WAV file"""
    out = tempfile.mktemp(suffix='.wav')
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = PIPER_LIB
    proc = subprocess.run(
        [PIPER_PATH, "--model", PIPER_VOICE, "--output_file", out],
        input=text.encode('utf-8'),
        env=env,
        capture_output=True,
    )
    if proc.returncode != 0:
        log.error(f"Piper error: {proc.stderr.decode()}")
        return ""
    return out


def ask_llm(user_text: str, history: list) -> str:
    """Ask LLM for response"""
    system_prompt = """Ты — вежливый продавец-консультант компании «Про Климат» (Хабаровск).
Компания занимается кондиционированием, вентиляцией, отоплением и тепловыми насосами Aokol.
Отвечай кратко, по делу, дружелюбно. Если не знаешь — предлагай перезвонить.
Телефон: 8(4212) 92-98-76. Сайт: climatepro.su"""

    messages = [{"role": "system", "content": system_prompt}] + history + [{"role": "user", "content": user_text}]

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
        r = requests.post(LLM_API_URL, headers=headers, json=payload, timeout=15)
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:
        log.error(f"LLM error: {e}")
        return "Извините, перезвоните нам по номеру 8-4212-92-98-76."


async def play_on_channel(channel_id, wav_path):
    """Play WAV on channel via ARI REST"""
    # Convert to 8kHz sln for Asterisk
    sln_path = wav_path.replace('.wav', '.sln')
    subprocess.run(['ffmpeg', '-y', '-i', wav_path, '-ar', '8000', '-ac', '1', '-f', 's16le', '-acodec', 'pcm_s16le', sln_path],
                   capture_output=True, timeout=10)

    # Read raw audio and play via ARI
    async with aiohttp.ClientSession() as session:
        auth = aiohttp.BasicAuth(ARI_USER, ARI_PASS)
        # Use playback API with media URI
        play_url = f"http://{ARI_HOST}:{ARI_PORT}/ari/channels/{channel_id}/play"
        # For now, just log
        log.info(f"Would play {sln_path} on {channel_id}")


async def handle_call(channel_id):
    """Handle a single call"""
    log.info(f"=== New call: {channel_id} ===")

    # Answer
    auth = aiohttp.BasicAuth(ARI_USER, ARI_PASS)
    async with aiohttp.ClientSession() as session:
        async with session.post(f"http://{ARI_HOST}:{ARI_PORT}/ari/channels/{channel_id}/answer", auth=auth) as resp:
            log.info(f"Answer: {resp.status}")

        # Welcome
        wav = synthesize(WELCOME_TEXT)
        if wav:
            # Convert to 8kHz mono wav (Asterisk native)
            conv_wav = wav.replace('.wav', '_8k.wav')
            subprocess.run(['ffmpeg', '-y', '-i', wav, '-ar', '8000', '-ac', '1', conv_wav], capture_output=True, timeout=10)

            # Play via ARI
            with open(conv_wav, 'rb') as f:
                audio_data = f.read()
            log.info(f"Synthesized {len(audio_data)} bytes of welcome audio")

            # Play using playback
            media_id = f"welcome_{channel_id}"
            async with session.post(
                f"http://{ARI_HOST}:{ARI_PORT}/ari/channels/{channel_id}/play",
                auth=auth,
                params={"media": f"sound:{conv_wav.replace('.wav', '')}"}
            ) as resp:
                log.info(f"Play result: {resp.status} {await resp.text()}")

    log.info(f"=== Call {channel_id} done ===")


async def main():
    log.info("Connecting to ARI WebSocket...")

    ws_url = f"ws://{ARI_HOST}:{ARI_PORT}/ari/events?app={APP_NAME}&api_key={ARI_USER}:{ARI_PASS}"

    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(ws_url) as ws:
            log.info("✅ Connected to ARI! Waiting for calls...")

            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    data = json.loads(msg.data)
                    event_type = data.get("type", "")
                    log.info(f"Event: {event_type}")

                    if event_type == "StasisStart":
                        channel = data.get("channel", {})
                        channel_id = channel.get("id", "unknown")
                        asyncio.create_task(handle_call(channel_id))

                    elif event_type == "StasisEnd":
                        channel_id = data.get("channel", {}).get("id", "unknown")
                        log.info(f"Call ended: {channel_id}")

                elif msg.type == aiohttp.WSMsgType.ERROR:
                    log.error(f"WS error: {ws.exception()}")
                    break

    log.info("Disconnected.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        log.info("Shutting down.")
