"""
ESL Client — Pure Python FreeSWITCH Event Socket Library client.

No dependency on python-ESL (swig). Uses raw TCP sockets with asyncio.

Protocol: FreeSWITCH Event Socket Library (ESL)
  - Connect to ESL (port 8021)
  - Originate calls via Telphin SIP trunk
  - Execute uuid_* commands
  - Listen for events (CHANNEL_ANSWER, CHANNEL_HANGUP, etc.)

Key design: Single reader coroutine that distributes messages
to event handlers and API callers via asyncio.Queue.

Constraints:
  - MAX_CONCURRENT_CALLS = 1 (1 CPU / 1 GB RAM)
  - Telphin SIP trunk on port 5080
  - CallerID: configured via CALLER_ID
"""

import asyncio
import logging
import os
import re
import stat
import time
from typing import Optional, Callable, Awaitable
from uuid import uuid4
from .telephony_contract import middleware_originate_command, parse_middleware_originate
from .secret_config import require_secret

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
ESL_HOST = os.getenv("ESL_HOST", "127.0.0.1")
ESL_PORT = int(os.getenv("ESL_PORT", "8021"))
ESL_PASSWORD = os.getenv("ESL_PASSWORD", "")

SIP_PROFILE = os.getenv("SIP_PROFILE", "telphin_out")
CALLER_ID = os.getenv("CALLER_ID", "")
CALLER_ID_NAME = os.getenv("CALLER_ID_NAME", "ProKlimat")

MAX_CONCURRENT_CALLS = int(os.getenv("MAX_CONCURRENT_CALLS", "1"))

FIFO_DIR = os.getenv("FIFO_DIR", "/tmp/ai_caller_fifos")
RECORD_DIR = os.getenv("RECORD_DIR", "/var/records/ai_caller")


# ---------------------------------------------------------------------------
# ESL Protocol helpers
# ---------------------------------------------------------------------------
class ESLMessage:
    """Parsed ESL message (command reply or event)."""

    def __init__(self):
        self.headers: dict[str, str] = {}
        self.body: str = ""
        self.content_type: str = ""

    def get_header(self, name: str) -> str:
        return self.headers.get(name, "")

    @property
    def reply_text(self) -> str:
        return self.body.strip()

    @property
    def is_ok(self) -> bool:
        return "+OK" in self.body or self.get_header("Reply-Text").startswith("+OK")


def _parse_esl_headers(data: str) -> dict[str, str]:
    """Parse ESL header lines into a dict."""
    headers = {}
    for line in data.split("\n"):
        if ": " in line:
            key, value = line.split(": ", 1)
            headers[key.strip()] = value.strip()
    return headers


async def _read_esl_message(reader: asyncio.StreamReader) -> Optional[ESLMessage]:
    """Read and parse an ESL message from the socket."""
    msg = ESLMessage()

    # Read headers until blank line
    header_lines = []
    while True:
        try:
            line_bytes = await reader.readline()
        except (ConnectionError, asyncio.IncompleteReadError):
            return None
        if not line_bytes:
            return None
        line = line_bytes.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            break
        header_lines.append(line)

    if not header_lines:
        return None

    msg.headers = _parse_esl_headers("\n".join(header_lines))
    msg.content_type = msg.headers.get("Content-Type", "")

    # Read body if Content-Length present
    content_length = int(msg.headers.get("Content-Length", "0"))
    if content_length > 0:
        try:
            body_bytes = await reader.readexactly(content_length)
            msg.body = body_bytes.decode("utf-8", errors="replace")
        except (ConnectionError, asyncio.IncompleteReadError):
            return None

    return msg


# ---------------------------------------------------------------------------
# ESL Client — single reader architecture
# ---------------------------------------------------------------------------
class PersistentFifoWriter:
    """Single-call FIFO writer; explicit ownership and serialized writes.

    A cancelled write may have already reached the reader. Never retry its
    complete frame automatically. Close explicitly at call teardown.
    """

    def __init__(self, path: str, chunk_size: int = 320):
        if type(chunk_size) is not int or chunk_size <= 0 or chunk_size % 2:
            raise ValueError("invalid PCM chunk size")
        self.path = path
        self.chunk_size = chunk_size
        self._fd: Optional[int] = None
        self._closed = False
        self._lock = asyncio.Lock()

    def _open(self):
        fd = os.open(self.path, os.O_WRONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
        try:
            if not stat.S_ISFIFO(os.fstat(fd).st_mode):
                raise OSError("audio destination is not FIFO")
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd

    async def write(self, pcm_data: bytes):
        if not isinstance(pcm_data, bytes) or len(pcm_data) % 2:
            raise ValueError("invalid PCM16")
        async with self._lock:
            if self._closed:
                raise RuntimeError("FIFO writer is closed")
            if not pcm_data:
                return
            if self._fd is None:
                self._open()
            try:
                await self._write_pcm(pcm_data)
            except asyncio.CancelledError:
                # The pipe remains open between utterances; no replay.
                raise
            except Exception:
                self._closed = True
                self._close_fd()
                raise

    async def _write_pcm(self, pcm_data: bytes):
        fd = self._fd
        chunk_size = self.chunk_size
        loop = asyncio.get_running_loop()
        deadline = loop.time()
        offset = 0
        while offset < len(pcm_data):
            end = min(offset + chunk_size, len(pcm_data))
            stalled_until = loop.time() + 0.25
            while offset < end:
                try:
                    written = os.write(fd, pcm_data[offset:end])
                except BlockingIOError:
                    if loop.time() >= stalled_until:
                        raise TimeoutError("FIFO backpressure timeout")
                    await asyncio.sleep(0.005)
                    continue
                except InterruptedError:
                    if loop.time() >= stalled_until:
                        raise TimeoutError("FIFO write interrupted repeatedly")
                    await asyncio.sleep(0)
                    continue
                if written <= 0:
                    raise OSError("FIFO write returned no progress")
                offset += written
                deadline += written / 16000
            # Avoid bursts after a slow reader, without adding fixed sleep overhead.
            deadline = max(deadline, loop.time())
            await asyncio.sleep(max(0.0, deadline - loop.time()))

    def _close_fd(self):
        fd, self._fd = self._fd, None
        if fd is not None:
            os.close(fd)

    async def close(self):
        async with self._lock:
            self._closed = True
            self._close_fd()


class ESLClient:
    """
    Pure-Python async ESL client for FreeSWITCH.

    Uses a SINGLE reader coroutine that reads all incoming messages
    and dispatches them via asyncio.Queue. This avoids the race
    condition where event_loop and api calls both try to read.

    Message routing:
      - "text/event-plain" → event handlers
      - "command/reply" → reply_queue (for api/bgapi callers)
      - "api/response" → reply_queue
      - "text/disconnect-notice" → reconnect logic
    """

    def __init__(self):
        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._connected = False
        self._authenticated = False
        self._active_calls: dict[str, dict] = {}
        self._event_handlers: dict[str, list[Callable]] = {}
        self._semaphore = asyncio.Semaphore(MAX_CONCURRENT_CALLS)
        self._reader_task: Optional[asyncio.Task] = None
        self._event_tasks: set[asyncio.Task] = set()
        self._max_event_tasks = 128
        self._event_overflows = 0
        self._running = False

        # Single queue for command replies
        self._reply_queue: asyncio.Queue[ESLMessage] = asyncio.Queue(maxsize=1)

        # Pending bgapi futures
        self._bgapi_futures: dict[str, asyncio.Future] = {}

        # Command ID counter for correlating replies
        self._cmd_lock = asyncio.Lock()
        self._command_channel_valid = True
        self._command_timeout_s = 10.0
        self._connect_timeout_s = 10.0
        self._lifecycle_lock = asyncio.Lock()
        self._reconciliation_guard = lambda: False
        self._event_scope = None

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------
    def set_reconciliation_guard(self, guard):
        self._reconciliation_guard = guard

    def _reconnect_blocked(self):
        return bool(self._active_calls or self._reconciliation_guard()
                    or any(not task.done() for task in self._event_tasks))

    async def reconnect_idle(self, *, attempts=3, base_delay=0.25, max_delay=2.0):
        if not 1 <= attempts <= 5 or not 0 < base_delay <= max_delay <= 5:
            raise ValueError("invalid reconnect policy")
        for attempt in range(attempts):
            if self._reconnect_blocked():
                return False
            if await self.connect():
                return True
            if attempt + 1 < attempts:
                await asyncio.sleep(min(max_delay, base_delay * 2 ** attempt))
        return False

    async def connect(self) -> bool:
        """Authenticate and subscribe within a bounded handshake."""
        async with self._lifecycle_lock:
            if self.is_connected and self._reader_task and not self._reader_task.done():
                return True
            # Reconnection during a call requires external reconciliation.
            if self._reconnect_blocked():
                logger.error("ESL reconnect refused while call state is unresolved")
                return False
            async with self._cmd_lock:
                await self._disconnect_unlocked()
                try:
                    await asyncio.wait_for(self._handshake(), self._connect_timeout_s)
                except asyncio.CancelledError:
                    await self._disconnect_unlocked()
                    raise
                except Exception as exc:
                    logger.error("ESL handshake failed: %s", type(exc).__name__)
                    await self._disconnect_unlocked()
                    return False
                self._reply_queue = asyncio.Queue(maxsize=1)
                self._command_channel_valid = True
                self._connected = True
                self._authenticated = True
                self._running = True
                self._reader_task = asyncio.create_task(self._reader_loop())
                logger.info("ESL authenticated and subscribed")
                return True

    async def _handshake(self):
        require_secret("ESL_PASSWORD", ESL_PASSWORD)
        from .secret_config import require_loopback
        require_loopback(ESL_HOST)
        self._reader, self._writer = await asyncio.open_connection(ESL_HOST, ESL_PORT)
        msg = await _read_esl_message(self._reader)
        if not msg or msg.content_type != "auth/request":
            raise ConnectionError("expected auth/request")
        self._writer.write((f"auth {ESL_PASSWORD}\n\n").encode("utf-8"))
        await self._writer.drain()
        reply = await _read_esl_message(self._reader)
        if not reply or reply.content_type != "command/reply" or not reply.is_ok:
            raise ConnectionError("authentication failed")
        self._writer.write(
            b"event plain CHANNEL_ANSWER CHANNEL_HANGUP CHANNEL_HANGUP_COMPLETE CUSTOM\n\n"
        )
        await self._writer.drain()
        reply = await _read_esl_message(self._reader)
        if not reply or reply.content_type != "command/reply" or not reply.is_ok:
            raise ConnectionError("event subscription failed")

    async def disconnect(self):
        """Close the socket and its tasks without awaiting the current task."""
        async with self._lifecycle_lock:
            await self._disconnect_unlocked()

    async def _disconnect_unlocked(self):
        self._running = False
        self._connected = False
        self._authenticated = False
        self._command_channel_valid = False
        writer, self._writer = self._writer, None
        self._reader = None
        if writer:
            writer.close()
        reader, self._reader_task = self._reader_task, None
        current = asyncio.current_task()
        tasks = [task for task in self._event_tasks if task is not current and not task.done()]
        if reader is not None and reader is not current and not reader.done():
            tasks.append(reader)
        for task in tasks:
            task.cancel()
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=2.0)
            if pending:
                logger.error("ESL cleanup: %d tasks still pending", len(pending))
        if writer:
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=2.0)
            except Exception:
                logger.warning("ESL socket close not confirmed")
        logger.info("ESL disconnected")

    @property
    def is_connected(self) -> bool:
        return self._connected and self._authenticated

    # ------------------------------------------------------------------
    # Single reader loop — THE ONLY PLACE that reads from socket
    # ------------------------------------------------------------------
    async def _reader_loop(self):
        """
        Background task: reads ALL incoming ESL messages and
        routes them to the correct destination.

        This is the ONLY coroutine that reads from self._reader.
        All other operations send commands and await the reply_queue.
        """
        while self._running:
            try:
                msg = await _read_esl_message(self._reader)
                if not msg:
                    # Connection lost
                    logger.warning("ESL: Connection lost")
                    self._invalidate_command_channel()
                    break

                content_type = msg.content_type

                if content_type == "text/event-plain":
                    # This is an event — dispatch to handlers
                    # Event callbacks may issue ESL commands or span an entire call.
                    # Never await them in the sole socket reader.
                    if len(self._event_tasks) >= self._max_event_tasks:
                        self._event_overflows += 1
                        logger.error("ESL event capacity exceeded; disconnecting instead of dropping events silently")
                        self._invalidate_command_channel()
                        break
                    task = asyncio.create_task(self._dispatch_event(msg))
                    self._event_tasks.add(task)
                    task.add_done_callback(self._event_done)

                elif content_type in ("command/reply", "api/response"):
                    # Never block the sole reader on an unsolicited reply.
                    if self._reply_queue.full():
                        logger.error("ESL reply queue overflow")
                        self._invalidate_command_channel()
                        break
                    self._reply_queue.put_nowait(msg)

                elif content_type == "text/disconnect-notice":
                    logger.warning("ESL: Disconnect notice received")
                    self._invalidate_command_channel()
                    break

                else:
                    logger.error("Unexpected ESL message type")
                    self._invalidate_command_channel()
                    break

            except asyncio.CancelledError:
                break
            except Exception:
                logger.error("Error in ESL reader loop")
                self._invalidate_command_channel()
                break

        logger.info("ESL reader loop exited")

    def _event_done(self, task: asyncio.Task):
        self._event_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("ESL event dispatch failed: %s", type(task.exception()).__name__)

    def set_event_scope(self, predicate):
        self._event_scope = predicate

    async def _dispatch_event(self, msg: ESLMessage):
        """Parse an event message and dispatch to handlers."""
        event_headers = _parse_esl_headers(msg.body)
        event_name = event_headers.get("Event-Name", "UNKNOWN")
        uuid = event_headers.get("Unique-ID", "")
        if self._event_scope is not None and not self._event_scope(uuid):
            return

        event_data = {
            "event_name": event_name,
            "uuid": uuid,
            "caller_id": event_headers.get("Caller-Caller-ID-Number", ""),
            "destination": event_headers.get("Caller-Destination-Number", ""),
            "answer_state": event_headers.get("Answer-State", ""),
            "hangup_cause": event_headers.get("Hangup-Cause", ""),
            "headers": event_headers,
        }

        if event_name == "CHANNEL_ANSWER":
            if self._event_scope is not None and uuid in self._active_calls:
                return
            self._active_calls[uuid] = {
                "answered_at": time.time(),
                "caller_id": event_data["caller_id"],
                "destination": event_data["destination"],
            }
            await self._dispatch("CHANNEL_ANSWER", event_data)

        elif event_name in ("CHANNEL_HANGUP", "CHANNEL_HANGUP_COMPLETE"):
            self._active_calls.pop(uuid, None)
            await self._dispatch("CHANNEL_HANGUP", event_data)

        elif event_name == "CUSTOM":
            event_data["subclass"] = event_headers.get("Event-Subclass", "")
            await self._dispatch("CUSTOM", event_data)

    # ------------------------------------------------------------------
    # Event handling
    # ------------------------------------------------------------------
    def on(self, event_name: str, handler: Callable[[dict], Awaitable[None]]):
        """Register an async event handler."""
        self._event_handlers.setdefault(event_name, []).append(handler)

    async def _dispatch(self, event_name: str, event_data: dict):
        """Dispatch an event to all registered handlers."""
        handlers = self._event_handlers.get(event_name, [])
        for handler in handlers:
            try:
                await handler(event_data)
            except Exception:
                logger.error("Error in event handler for %s", event_name)

    # ------------------------------------------------------------------
    # Low-level send/receive (ALL reads go through reply_queue)
    # ------------------------------------------------------------------
    async def _send_command(self, command: str):
        """Send an ESL command."""
        if not self._writer:
            return
        self._writer.write((command + "\n\n").encode("utf-8"))
        await self._writer.drain()

    def _invalidate_command_channel(self):
        # ESL replies are ordered, not correlated by request ID. Once a
        # command times out or is cancelled, no later reply is trustworthy.
        self._command_channel_valid = False
        self._connected = False
        self._authenticated = False
        self._running = False
        if self._writer:
            self._writer.close()

    async def _command_reply(self, command, expected_type):
        async with self._cmd_lock:
            if not self._command_channel_valid:
                return None
            try:
                await asyncio.wait_for(self._send_command(command), self._command_timeout_s)
                reply = await asyncio.wait_for(self._reply_queue.get(), self._command_timeout_s)
                if reply.content_type != expected_type:
                    self._invalidate_command_channel()
                    logger.error("Unexpected ESL reply type; command channel invalidated")
                    return None
                return reply
            except asyncio.CancelledError:
                self._invalidate_command_channel()
                raise
            except Exception as exc:
                self._invalidate_command_channel()
                logger.error("ESL command failed: %s; channel invalidated", type(exc).__name__)
                return None

    async def _send_api(self, command: str) -> Optional[ESLMessage]:
        """Send an API command and wait for its ordered response."""
        return await self._command_reply(f"api {command}", "api/response")

    async def _send_bgapi(self, command: str) -> Optional[str]:
        """Send a background API command. Returns Job-UUID."""
        reply = await self._command_reply(f"bgapi {command}", "command/reply")
        if reply:
            reply_text = reply.get_header("Reply-Text") or reply.body
            if reply_text.startswith("+OK"):
                return reply_text.removeprefix("+OK").strip() or None
        return None

    # ------------------------------------------------------------------
    # Call origination
    # ------------------------------------------------------------------
    async def originate(
        self,
        destination: str,
        caller_id: Optional[str] = None,
        context: str = "public",
        variables: Optional[dict] = None,
        *,
        session_uuid: Optional[str] = None,
    ) -> Optional[str]:
        """Only an exact +OK for the preassigned UUID acknowledges originate."""
        if context != "public":
            raise ValueError("unsupported originate context")
        expected = session_uuid or str(uuid4())
        cmd = middleware_originate_command(
            expected, destination, caller_id or CALLER_ID, SIP_PROFILE, variables)
        if not self.is_connected:
            return None
        async with self._semaphore:
            result = await self._send_api(cmd)
            return parse_middleware_originate(result.body if result else None, expected)

    # ------------------------------------------------------------------
    # FIFO pipe management
    # ------------------------------------------------------------------
    async def create_fifo(self, call_id: str) -> str:
        """Create a named pipe (FIFO) for streaming audio."""
        os.makedirs(FIFO_DIR, exist_ok=True)
        fifo_path = os.path.join(FIFO_DIR, call_id)

        if os.path.exists(fifo_path):
            os.unlink(fifo_path)

        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, lambda: os.mkfifo(fifo_path))
        os.chmod(fifo_path, stat.S_IRUSR | stat.S_IWUSR)
        logger.debug("Created FIFO: %s", fifo_path)
        return fifo_path

    async def remove_fifo(self, fifo_path: str):
        """Remove a FIFO pipe."""
        try:
            if os.path.exists(fifo_path):
                os.unlink(fifo_path)
        except OSError:
            logger.warning("Failed to remove FIFO: %s", fifo_path)

    # ------------------------------------------------------------------
    # Session commands
    # ------------------------------------------------------------------
    async def execute_uuid_cmd(self, uuid: str, app: str, args: str = "") -> bool:
        """Execute a uuid_* FreeSWITCH API command."""
        cmd = f"uuid_{app} {uuid} {args}".strip()
        result = await self._send_api(cmd)
        if result:
            return "+OK" in result.body or result.is_ok
        return False

    async def playback(self, uuid: str, audio_path: str) -> bool:
        """Play audio file to a session."""
        return await self.execute_uuid_cmd(uuid, "broadcast", f"playback::{audio_path}")

    async def start_record(self, uuid: str, record_path: Optional[str] = None) -> bool:
        """Start recording a session."""
        from .recording_validation import prepare_recording, recording_ack
        from pathlib import Path
        from uuid import UUID
        expected = Path(RECORD_DIR) / (str(UUID(uuid)) + ".wav")
        if record_path is not None and Path(record_path) != expected:
            raise ValueError("recording path must match reserved session UUID")
        path = prepare_recording(RECORD_DIR, uuid)
        result = await self._send_api(f"uuid_record {uuid} start {path}")
        return result is not None and recording_ack(result.body)

    async def stop_record(self, uuid: str) -> bool:
        """Stop recording a session."""
        from .recording_validation import require_private_directory, recording_ack
        from uuid import UUID
        path = require_private_directory(RECORD_DIR) / (str(UUID(uuid)) + ".wav")
        result = await self._send_api(f"uuid_record {uuid} stop {path}")
        return result is not None and recording_ack(result.body)

    async def hangup(self, uuid: str, cause: str = "NORMAL_CLEARING") -> bool:
        """Hang up a session."""
        result = await self._send_api(f"uuid_kill {uuid} {cause}")
        return result is not None and result.body.strip().startswith("+OK")

    async def transfer(self, uuid: str, dest: str) -> bool:
        """Transfer a session."""
        result = await self._send_api(f"uuid_transfer {uuid} {dest}")
        return result is not None and result.body.strip().startswith("+OK")

    async def send_dtmf(self, uuid: str, dtmf: str) -> bool:
        """Send DTMF to a session."""
        result = await self._send_api(f"uuid_send_dtmf {uuid} {dtmf}")
        return result is not None

    async def broadcast(self, uuid: str, path: str) -> bool:
        """Broadcast audio to a session."""
        return await self.execute_uuid_cmd(uuid, "broadcast", f"playback::{path}")

    # ------------------------------------------------------------------
    # Audio streaming via FIFO
    # ------------------------------------------------------------------
    async def stream_pcm_to_fifo(
        self,
        fifo_path: str,
        pcm_data: bytes,
        chunk_size: int = 320,
    ):
        """Compatibility path: one writer per invocation."""
        if not pcm_data:
            return
        writer = PersistentFifoWriter(fifo_path, chunk_size)
        try:
            await writer.write(pcm_data)
        finally:
            await writer.close()

    # ------------------------------------------------------------------
    # Status / diagnostics
    # ------------------------------------------------------------------
    @property
    def active_call_count(self) -> int:
        return len(self._active_calls)

    @property
    def active_calls(self) -> dict:
        return dict(self._active_calls)

    async def get_calls_count(self) -> int:
        """Return number of active calls."""
        if not self.is_connected:
            return 0
        result = await self._send_api("show calls count")
        if result:
            try:
                return int(result.body.strip().split("\n")[0])
            except (ValueError, IndexError):
                return 0
        return 0


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------
esl_client = ESLClient()
