"""Small, testable primitives for the existing v8 file-based audio path."""
import asyncio


class PCMFrameBuffer:
    """Preserve partial PCM frames across successive file reads."""
    def __init__(self, frame_size):
        if frame_size <= 0 or frame_size % 2:
            raise ValueError("frame size must be a positive even byte count")
        self.frame_size = frame_size
        self._tail = bytearray()

    def feed(self, data):
        self._tail.extend(data)
        end = len(self._tail) // self.frame_size * self.frame_size
        frames = [bytes(self._tail[i:i + self.frame_size])
                  for i in range(0, end, self.frame_size)]
        del self._tail[:end]
        return frames

    def reset(self):
        self._tail.clear()


class ResponseMailbox:
    """A completed response remains available until consumed, even if early.

    The legacy dialogue permits one outstanding completed response. Unexpected
    additional completions fail closed rather than overwriting text.
    """
    def __init__(self):
        self._ready = asyncio.Event()
        self._pending = None
        self._failure = None

    def publish(self, text):
        if self._failure:
            return
        if self._pending is not None:
            self.fail("unconsumed_response")
            raise RuntimeError("unconsumed response")
        self._pending = text
        self._ready.set()

    def fail(self, reason):
        self._failure = self._failure or reason
        self._ready.set()

    async def take(self, timeout):
        await asyncio.wait_for(self._ready.wait(), timeout)
        if self._failure:
            raise ConnectionError(self._failure)
        result = self._pending
        self._pending = None
        self._ready.clear()
        return result
