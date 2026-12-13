"""Bounded asynchronous PCM playback. No telephony-specific assumptions."""
import asyncio
import time


class PlaybackOverflow(RuntimeError):
    pass


class AudioPlayback:
    def __init__(self, sink, max_bytes=64000, timeout=5.0):
        self.sink = sink
        self.max_bytes = max_bytes
        self.timeout = timeout
        self.queue = asyncio.Queue()
        self.pending_bytes = 0
        self.peak_bytes = 0
        self.max_wait_ms = 0.0
        self.delivered_bytes = 0
        self.overflows = 0
        self.task = None
        self.failed = False

    def start(self):
        if self.task is None:
            self.task = asyncio.create_task(self._run())

    def submit(self, pcm):
        if self.failed or self.task is None or self.task.done():
            raise PlaybackOverflow("playback_unavailable")
        if not isinstance(pcm, bytes) or len(pcm) % 2:
            raise ValueError("invalid PCM16")
        if not pcm:
            return
        if self.pending_bytes + len(pcm) > self.max_bytes:
            self.overflows += 1
            raise PlaybackOverflow("playback_buffer_full")
        self.pending_bytes += len(pcm)
        self.peak_bytes = max(self.peak_bytes, self.pending_bytes)
        self.queue.put_nowait((time.monotonic(), pcm))

    async def _run(self):
        try:
            while True:
                queued, pcm = await self.queue.get()
                try:
                    self.max_wait_ms = max(self.max_wait_ms, (time.monotonic()-queued)*1000)
                    await asyncio.wait_for(self.sink(pcm), self.timeout)
                    self.delivered_bytes += len(pcm)
                finally:
                    self.pending_bytes -= len(pcm)
                    self.queue.task_done()
        except asyncio.CancelledError:
            raise
        except Exception:
            self.failed = True
        finally:
            self.clear()

    def clear(self):
        while not self.queue.empty():
            _, pcm = self.queue.get_nowait()
            self.pending_bytes -= len(pcm)
            self.queue.task_done()

    async def close(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
        self.clear()
