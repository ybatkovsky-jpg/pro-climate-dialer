#!/usr/bin/env python3
# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy telephony route disabled; use middleware ESL or authorized v8 staging")

"""One-shot call: call number and speak a specific message, then hang up"""
import asyncio, socket, re, os, requests, wave, struct, logging
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

YC_API_KEY = ""
YC_FOLDER_ID = "b1gv767tsg1v77j2bi1r"
ESL_HOST = "127.0.0.1"
ESL_PORT = 8021
ESL_PASSWORD = ""
SIP_PROFILE = "telphin"
CALLER_ID = os.getenv("CALLER_ID", "")
TARGET_PHONE = os.getenv("TARGET_PHONE", "")

SOUNDS_DIR = Path("/opt/freeswitch/sounds/custom")
SOUNDS_DIR.mkdir(parents=True, exist_ok=True)

MESSAGE = "Владимир, поздравляю вас с повышением, с этого дня Вы Владыка Ситхов, хммм.. да тут нет ошибки, действительно хуев Владыка, похоже это круче Путина. Сегодня еще отдыхай, завтра с новыми силами в бой!"

async def yandex_tts(text, output_path):
    """Generate TTS audio using Yandex SpeechKit"""
    url = "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize"
    headers = {"Authorization": f"Api-Key {YC_API_KEY}"}
    data = {
        "text": text,
        "lang": "ru-RU",
        "voice": "alena",
        "emotion": "good",
        "speed": "0.95",
        "format": "lpcm",
        "sampleRateHertz": "8000",
        "folderId": YC_FOLDER_ID,
    }
    try:
        resp = requests.post(url, headers=headers, data=data, timeout=10)
        if resp.status_code != 200:
            log.error(f"TTS error: {resp.status_code} {resp.text[:200]}")
            return False
        raw_pcm = resp.content
        # Write as WAV (8kHz, 16-bit, mono)
        with wave.open(str(output_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(8000)
            wf.writeframes(raw_pcm)
        log.info(f"TTS saved: {output_path} ({len(raw_pcm)} bytes PCM)")
        return True
    except Exception as e:
        log.error(f"TTS exception: {e}")
        return False

class SimpleESL:
    def __init__(self, host, port, password):
        self.host, self.port, self.password = host, port, password
        self.sock = None
        self._buf = b""

    async def connect(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.connect((self.host, self.port))
        self.sock.settimeout(10)
        resp = self._read_headers()
        self._send(f"auth {self.password}\n\n")
        resp = self._read_headers()
        if "+OK" not in resp.get("Reply-Text", ""):
            raise Exception(f"Auth failed")
        log.info("[ESL] Connected")

    def _send(self, data):
        self.sock.sendall(data.encode())

    def _read_headers(self):
        while b"\n\n" not in self._buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            self._buf += chunk
        header_end = self._buf.find(b"\n\n")
        if header_end < 0:
            return {}
        header_data = self._buf[:header_end].decode(errors="replace")
        self._buf = self._buf[header_end + 2:]
        result = {}
        for line in header_data.split("\n"):
            if ": " in line:
                k, v = line.split(": ", 1)
                result[k.strip()] = v.strip()
        return result

    async def api(self, cmd):
        self._send(f"api {cmd}\n\n")
        resp = self._read_headers()
        return resp.get("Reply-Text", "")

    async def send_event(self, cmd):
        self._send(f"sendmsg {cmd}\n\n")
        await asyncio.sleep(0.1)

    def close(self):
        if self.sock:
            self.sock.close()

async def main():
    # Step 1: Generate TTS
    wav_path = SOUNDS_DIR / "test_message_vladimir.wav"
    log.info(f"Generating TTS for message...")
    tts_ok = await yandex_tts(MESSAGE, wav_path)
    if not tts_ok:
        log.error("TTS failed, aborting")
        return

    # Step 2: Connect to FreeSWITCH ESL
    esl = SimpleESL(ESL_HOST, ESL_PORT, ESL_PASSWORD)
    await esl.connect()

    # Step 3: Originate call
    phone = TARGET_PHONE
    if phone.startswith("8"):
        phone = "7" + phone[1:]
    
    log.info(f"Calling {phone}...")
    cmd = (f"originate "
           f"{{origination_caller_id_number={CALLER_ID},"
           f"origination_caller_id_name=ProKlimat,"
           f"return_ring_ready=true}}"
           f"sofia/gateway/{SIP_PROFILE}/{phone} "
           f"&park()")
    result = await esl.api(cmd)
    log.info(f"Originate result: {result[:300]}")
    
    if "+OK" not in result:
        log.error("Call failed!")
        esl.close()
        return

    # Extract UUID
    match = re.search(r'[\w]{8}-[\w]{4}-[\w]{4}-[\w]{4}-[\w]{12}', result)
    if not match:
        log.error("No UUID found")
        esl.close()
        return
    uuid = match.group(0)
    log.info(f"Call UUID: {uuid}")

    # Step 4: Wait for answer
    log.info("Waiting for answer (5s)...")
    await asyncio.sleep(5)

    # Step 5: Play the message
    log.info(f"Playing audio: {wav_path}")
    playback_cmd = (f"{uuid}\n"
                    f"call-command: execute\n"
                    f"execute-app-name: playback\n"
                    f"execute-app-arg: {wav_path}\n")
    await esl.send_event(playback_cmd)
    
    # Step 6: Wait for playback to finish (estimate duration)
    file_size = wav_path.stat().st_size
    # WAV: 8000 samples/sec * 2 bytes/sample = 16000 bytes/sec
    duration = (file_size - 44) / 16000  # subtract WAV header
    log.info(f"Audio duration: {duration:.1f}s, waiting for playback...")
    await asyncio.sleep(duration + 3)  # extra 3s buffer

    # Step 7: Hang up
    log.info("Hanging up...")
    await esl.api(f"uuid_kill {uuid}")
    
    esl.close()
    log.info("Call complete!")

if __name__ == "__main__":
    asyncio.run(main())
