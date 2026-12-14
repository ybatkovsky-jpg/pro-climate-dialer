# Archived reference: execution/import is deliberately prohibited.
raise RuntimeError("Legacy telephony route disabled; use middleware ESL or authorized v8 staging")


import asyncio, sys, os, time, wave, socket, re, struct
sys.path.insert(0, '/opt/ai-caller')
from dotenv import load_dotenv
load_dotenv("/opt/ai-caller/.env")
import aiohttp

YC_API_KEY = os.getenv("YC_API_KEY", "")
YC_FOLDER_ID = os.getenv("YC_FOLDER_ID", "")
ESL_HOST = "127.0.0.1"
ESL_PORT = 8021
ESL_PASSWORD = ""
class ESLClient:
    def __init__(self, host, port, password):
        self.host = host
        self.port = port
        self.password = password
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

    def _send(self, data):
        self.sock.sendall(data.encode())

    def _read_headers(self):
        while b"\n\n" not in self._buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError()
            self._buf += chunk
        header_data, _, self._buf = self._buf.partition(b"\n\n")
        headers = {}
        for line in header_data.decode('utf-8', errors='replace').split("\n"):
            if ": " in line:
                key, val = line.split(": ", 1)
                headers[key.strip()] = val.strip()
        return headers

    async def api(self, cmd):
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

async def yandex_tts(text, output_path, voice="alena", emotion="good", speed=0.95):
    url = "https://tts.api.cloud.yandex.net/speech/v1/tts:synthesize"
    headers = {"Authorization": f"Api-Key {YC_API_KEY}"}
    data = {"text": text, "lang": "ru-RU", "voice": voice, "emotion": emotion,
            "speed": str(speed), "folderId": YC_FOLDER_ID, "format": "lpcm", "sampleRateHertz": "8000"}
    async with aiohttp.ClientSession() as session:
        async with session.post(url, headers=headers, data=data, timeout=aiohttp.ClientTimeout(total=15)) as resp:
            if resp.status != 200:
                error = await resp.text()
                print(f"TTS Error {resp.status}: {error[:200]}")
                return False
            pcm_data = await resp.read()
    with wave.open(str(output_path), 'wb') as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(8000)
        wf.writeframes(pcm_data)
    duration = len(pcm_data) / 2 / 8000
    print(f"TTS OK: ~{duration:.1f}s audio")
    return True

async def main():
    PHONE = "89145481115"
    CALLER_ID = "74212929876"
    MESSAGE = "Владимир, поздравляю вас с повышением, с этого дня Вы Владыка Ситхов, хммм.. да тут нет ошибки, действительно хуев Владыка, похоже это круче Путина. Сегодня еще отдыхай, завтра с новыми силами в бой!"

    # Generate TTS first
    wav_path = "/opt/freeswitch/sounds/custom/vladimir_msg.wav"
    print(f"Generating TTS for: {MESSAGE[:60]}...")
    ok = await yandex_tts(MESSAGE, wav_path)
    if not ok:
        print("TTS failed!")
        return

    # Connect to FreeSWITCH
    esl = ESLClient(ESL_HOST, ESL_PORT, ESL_PASSWORD)
    await esl.connect()
    print("ESL connected")

    # Originate call
    cmd = (f"originate {{origination_caller_id_number={CALLER_ID},"
           f"origination_caller_id_name=ProKlimat,return_ring_ready=true}}"
           f"sofia/gateway/telphin/{PHONE} &park()")
    print(f"Calling {PHONE}...")
    result = await esl.api(cmd)
    print(f"Originate result: {result[:300]}")

    if "+OK" not in result:
        print("Call failed!")
        esl.sock.close()
        return

    # Extract UUID
    match = re.search(r'[\w]{8}-[\w]{4}-[\w]{4}-[\w]{4}-[\w]{12}', result)
    if not match:
        print("No UUID found")
        esl.sock.close()
        return
    uuid = match.group(0)
    print(f"Call UUID: {uuid}")

    # Wait for answer
    await asyncio.sleep(3)

    # Play the message
    print(f"Playing message...")
    await esl.api(f"uuid_break {uuid} all")
    await asyncio.sleep(0.1)
    await esl.api(f"uuid_broadcast {uuid} {wav_path} aleg")

    # Wait for audio to finish
    with wave.open(wav_path, 'rb') as wf:
        duration = wf.getnframes() / wf.getframerate()
    print(f"Audio duration: {duration:.1f}s, waiting...")
    await asyncio.sleep(duration + 2)

    # Hang up
    await esl.api(f"uuid_kill {uuid}")
    print("Call completed!")
    esl.sock.close()

asyncio.run(main())
