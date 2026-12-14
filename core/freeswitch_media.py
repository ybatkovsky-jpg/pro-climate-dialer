"""Staging bridge for commercial mod_audio_stream 1.1.0, not Community.

FreeSWITCH connects to a one-use authenticated loopback WebSocket.
Binary input/output is mono PCM16 LE 8 kHz, nominal 20 ms frames.
The command and actual acoustic behavior require FreeSWITCH verification.
"""
import asyncio
import hmac
import math
import re
import secrets
from uuid import UUID

from aiohttp import web, WSMsgType
from .streaming_contracts import TELEPHONY_PCM


class MediaTransportError(ConnectionError):
    def __init__(self, reason):
        super().__init__(reason)
        self.media_reason = reason


class MediaBridge:
    input_format = TELEPHONY_PCM

    def __init__(self, esl, uuid, *, timeout_s=2, max_in_frames=50):
        self.esl = esl
        self.uuid = str(UUID(uuid))
        if not math.isfinite(timeout_s) or not 0 < timeout_s <= 10:
            raise ValueError("invalid media timeout")
        if type(max_in_frames) is not int or not 1 <= max_in_frames <= 250:
            raise ValueError("invalid media queue capacity")
        self.timeout_s = timeout_s
        self.token = secrets.token_urlsafe(32)
        self.ready = asyncio.Event()
        self.closed = asyncio.Event()
        self._queue = asyncio.Queue(maxsize=max_in_frames)
        self._ws = None
        self._runner = None
        self._used = False
        self._send_lock = asyncio.Lock()
        self._failure = None
        self._started = False
        self._start_attempted = False
        self._terminal_confirmed = False
        self._last_send = None
        self.frames_in = self.frames_out = 0
        self.input_queue_peak = 0
        self.input_overflows = 0
        self.flushes = 0

    async def listen(self):
        if self._runner is not None or self.closed.is_set():
            raise RuntimeError("bridge not reusable")
        app = web.Application()
        app.router.add_get("/media/{uuid}", self._connect)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        return self.port

    async def _command(self, command):
        result = await self.esl.api(command)
        if not isinstance(result, str) or not re.match(r"^\+OK(?:\s|$)", result.strip()):
            raise ConnectionError("FreeSWITCH media command rejected")

    async def start(self):
        if self._runner is None or self._start_attempted or self.closed.is_set():
            raise RuntimeError("invalid bridge state")
        self._start_attempted = True
        # The token is only sent over the local ESL channel and HTTP loopback.
        # Disable logging of sensitive channel vars in staging FreeSWITCH config.
        options = {
            "STREAM_PLAYBACK": "true", "STREAM_SAMPLE_RATE": "8000",
            "STREAM_PLAYBACK_MODE": "direct", "STREAM_BUFFER_SIZE": "20",
            "STREAM_NO_RECONNECT": "true", "STREAM_SUPPRESS_LOG": "true",
            "STREAM_EXTRA_HEADERS": '{"Authorization":"Bearer ' + self.token + '"}',
        }
        try:
            for name, value in options.items():
                await self._command(f"uuid_setvar {self.uuid} {name} {value}")
            await self._command(f"uuid_audio_stream {self.uuid} start ws://127.0.0.1:{self.port}/media/{self.uuid} mono 8k")
            self._started = True
            await asyncio.wait_for(self.ready.wait(), self.timeout_s)
            if self.closed.is_set():
                raise ConnectionError("media connection closed during start")
        except BaseException:
            self.closed.set()
            raise

    async def _connect(self, request):
        expected = "Bearer " + self.token
        actual = request.headers.get("Authorization", "")
        if (self._used or self.closed.is_set() or not self._start_attempted
                or request.match_info["uuid"] != self.uuid
                or not hmac.compare_digest(actual.encode(), expected.encode())):
            raise web.HTTPForbidden()
        # Claim before any await, so concurrent connections cannot steal a call.
        self._used = True
        ws = web.WebSocketResponse(max_msg_size=8192, compress=False, heartbeat=10)
        self._ws = ws
        try:
            await ws.prepare(request)
            self.ready.set()
            pending = bytearray()
            async for msg in ws:
                if msg.type != WSMsgType.BINARY:
                    raise ValueError("unexpected media message")
                if not msg.data or len(msg.data) % 2:
                    raise ValueError("invalid PCM16 message")
                pending.extend(msg.data)
                while len(pending) >= 320:
                    try:
                        self._queue.put_nowait(bytes(pending[:320]))
                    except asyncio.QueueFull:
                        self.input_overflows += 1
                        raise BufferError("media_input_overflow") from None
                    self.input_queue_peak = max(self.input_queue_peak, self._queue.qsize())
                    del pending[:320]
                    self.frames_in += 1
            if pending:
                raise ValueError("incomplete terminal PCM frame")
        except Exception as exc:
            self._failure = ("media_input_overflow" if isinstance(exc, BufferError)
                             else "media_protocol_error" if isinstance(exc, ValueError)
                             else "media_transport_error")
        finally:
            self.closed.set()
            await ws.close()
        return ws

    def _closed_error(self):
        return MediaTransportError(self._failure or "media_closed")

    async def receive(self):
        # Never pass stale audio to the model after a transport failure.
        if self.closed.is_set():
            raise self._closed_error()
        get = asyncio.create_task(self._queue.get())
        stop = asyncio.create_task(self.closed.wait())
        try:
            done, _ = await asyncio.wait((get, stop), timeout=self.timeout_s,
                                         return_when=asyncio.FIRST_COMPLETED)
            # An elapsed wait is a deadline decision, even if close() runs
            # immediately after the wait timer fires.
            if not done:
                raise TimeoutError("media input stalled")
            if stop in done or self.closed.is_set():
                raise self._closed_error()
            if get not in done:
                raise TimeoutError("media input stalled")
            return get.result()
        finally:
            for task in (get, stop):
                if not task.done():
                    task.cancel()
            await asyncio.gather(get, stop, return_exceptions=True)

    async def write(self, pcm):
        if not isinstance(pcm, bytes) or not 0 < len(pcm) <= 320 or len(pcm) % 2:
            raise ValueError("expected at most one PCM16 telephone frame")
        async with self._send_lock:
            if not self._started or self.closed.is_set() or self._ws is None:
                raise ConnectionError("media unavailable")
            # Pace at real-time rate, so provider bursts cannot fill FS playback.
            now = asyncio.get_running_loop().time()
            if self._last_send is not None:
                await asyncio.sleep(max(0, self._last_send - now))
            sending = asyncio.create_task(asyncio.wait_for(self._ws.send_bytes(pcm), self.timeout_s))
            try:
                await asyncio.shield(sending)
            except asyncio.CancelledError:
                # Finish the single in-flight frame before the subsequent break.
                # Never resend it. This keeps ordinary barge-in from killing WS.
                try:
                    await asyncio.shield(sending)
                except BaseException:
                    self.closed.set()
                    sending.cancel()
                    raise
                self.frames_out += 1
                self._last_send = asyncio.get_running_loop().time() + len(pcm) / 16000
                raise
            except BaseException:
                self.closed.set()
                raise
            self.frames_out += 1
            self._last_send = asyncio.get_running_loop().time() + len(pcm) / 16000

    def mark_terminal(self):
        """Only called after a correlated terminal ESL event."""
        self._terminal_confirmed = True
        self.closed.set()

    async def flush(self):
        # Command ACK proves acceptance, not audible stop or TCP ordering.
        # Callers must cancel the producer first; no subsequent PCM until ACK.
        async with self._send_lock:
            if self._terminal_confirmed:
                return
            if self.closed.is_set() or not self._started:
                raise ConnectionError("cannot confirm playback flush")
            try:
                await self._command(f"uuid_audio_stream {self.uuid} break")
                self._last_send = None
                self.flushes += 1
            except BaseException:
                self.closed.set()
                raise

    async def close(self, *, terminal_confirmed=False):
        self.closed.set()
        try:
            if self._start_attempted and not (terminal_confirmed or self._terminal_confirmed):
                await self._command(f"uuid_audio_stream {self.uuid} stop")
        finally:
            try:
                if self._ws is not None:
                    await self._ws.close()
            finally:
                if self._runner is not None:
                    await self._runner.cleanup()
