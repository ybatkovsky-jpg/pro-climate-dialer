"""Nonblocking ESL transport for the existing v8 agent.

Commands and asynchronous events use independent authenticated connections.
Never retry an ambiguous command; disconnect requires reconciliation.
"""
import asyncio


async def read_message(reader):
    headers = {}
    total = 0
    while True:
        line = await reader.readline()
        if not line:
            raise ConnectionError("ESL disconnected")
        total += len(line)
        if total > 65536:
            raise ConnectionError("ESL headers too large")
        if not line.strip():
            break
        key, sep, value = line.decode("utf-8", errors="replace").partition(":")
        if not sep or key.strip() in headers:
            raise ConnectionError("invalid ESL headers")
        headers[key.strip()] = value.strip()
    try:
        size = int(headers.get("Content-Length", "0"))
        if not 0 <= size <= 1024 * 1024:
            raise ValueError()
    except ValueError:
        raise ConnectionError("invalid ESL content length") from None
    body = (await reader.readexactly(size)).decode("utf-8", errors="replace")
    return headers, body


class LegacyESLClient:
    def __init__(self, host, port, password, *, timeout=10.0, event_capacity=256):
        if not 0 < timeout <= 120 or not 1 <= event_capacity <= 4096:
            raise ValueError("invalid ESL transport limits")
        if not password or any(c in password for c in "\r\n"):
            raise ValueError("invalid ESL password")
        from .secret_config import require_loopback
        require_loopback(host)
        self.host, self.port, self.password = host, port, password
        self.timeout = timeout
        self._command = None
        self._events = None
        self._event_task = None
        self._queue = asyncio.Queue(maxsize=event_capacity)
        self._failure = None
        self._lock = asyncio.Lock()
        self._closed = False

    async def _send(self, writer, command):
        if "\n" in command or "\r" in command:
            raise ValueError("invalid ESL command")
        writer.write((command + "\n\n").encode())
        await writer.drain()

    async def _open(self):
        writer = None
        try:
            async with asyncio.timeout(self.timeout):
                reader, writer = await asyncio.open_connection(self.host, self.port)
                headers, _ = await read_message(reader)
                if headers.get("Content-Type") != "auth/request":
                    raise ConnectionError("missing ESL auth request")
                await self._send(writer, "auth " + self.password)
                headers, _ = await read_message(reader)
                if headers.get("Content-Type") != "command/reply" or not headers.get("Reply-Text", "").startswith("+OK"):
                    raise ConnectionError("ESL authentication rejected")
                return reader, writer
        except BaseException:
            if writer:
                writer.close()
            raise

    async def connect(self):
        if self._closed or self._command is not None:
            raise RuntimeError("ESL client cannot reconnect")
        self._command = await self._open()

    async def subscribe_events(self):
        if self._closed or self._command is None or self._events is not None:
            raise RuntimeError("invalid ESL subscription state")
        self._events = await self._open()
        reader, writer = self._events
        try:
            async with asyncio.timeout(self.timeout):
                await self._send(writer, "event plain CHANNEL_ANSWER CHANNEL_HANGUP CHANNEL_DESTROY CHANNEL_CREATE")
                headers, _ = await read_message(reader)
                if headers.get("Content-Type") != "command/reply" or not headers.get("Reply-Text", "").startswith("+OK"):
                    raise ConnectionError("ESL subscription rejected")
            self._event_task = asyncio.create_task(self._receive_events())
        except BaseException:
            self.close()
            raise

    async def _receive_events(self):
        reader, _ = self._events
        try:
            while True:
                headers, body = await read_message(reader)
                if headers.get("Content-Type") != "text/event-plain":
                    raise ConnectionError("unexpected ESL event message")
                event = dict(headers)
                for line in body.splitlines():
                    key, sep, value = line.partition(":")
                    if sep:
                        event[key.strip()] = value.strip()
                self._queue.put_nowait(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._failure = type(exc).__name__
            # No stale events may be acted on after the transport is invalid.
            while not self._queue.empty():
                self._queue.get_nowait()
            self._queue.put_nowait(None)
            self.close(cancel_reader=False)

    async def api(self, cmd):
        async with self._lock:
            if self._closed or self._command is None:
                raise ConnectionError("ESL command transport unavailable")
            reader, writer = self._command
            try:
                async with asyncio.timeout(self.timeout):
                    await self._send(writer, "api " + cmd)
                    headers, body = await read_message(reader)
                    if headers.get("Content-Type") != "api/response":
                        raise ConnectionError("unexpected ESL command response")
                    return body.strip()
            except BaseException:
                self.close()
                raise

    async def read_event(self, timeout=1.0):
        if self._closed or self._events is None:
            raise ConnectionError("ESL event transport unavailable")
        try:
            event = await asyncio.wait_for(self._queue.get(), timeout)
        except asyncio.TimeoutError:
            if self._closed:
                raise ConnectionError("ESL disconnected")
            return None
        if event is None or self._closed:
            raise ConnectionError("ESL event stream failed")
        return event

    def close(self, *, cancel_reader=True):
        self._closed = True
        if cancel_reader and self._event_task is not None:
            self._event_task.cancel()
        for connection in (self._command, self._events):
            if connection:
                connection[1].close()
