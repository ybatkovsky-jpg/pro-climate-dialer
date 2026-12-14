"""Validate finalized PCM WAV recordings before publishing their paths."""
import wave
import os
import errno
import re
import stat
from uuid import UUID
from pathlib import Path


def wav_duration(path):
    if not path or not Path(path).is_file():
        raise ValueError("recording file missing")
    with wave.open(str(path), "rb") as wav:
        if wav.getcomptype() != "NONE" or wav.getsampwidth() != 2:
            raise ValueError("recording must be PCM16 WAV")
        if wav.getnchannels() not in (1, 2) or not 8000 <= wav.getframerate() <= 48000:
            raise ValueError("unsupported recording format")
        frames = wav.getnframes()
        data = wav.readframes(frames)
        if frames <= 0 or len(data) != frames * wav.getnchannels() * wav.getsampwidth():
            raise ValueError("truncated or empty recording")
        return frames / wav.getframerate()


def require_private_directory(directory, *, create=False):
    """Live recording is POSIX-only until equivalent ACL checks are implemented."""
    if os.name != "posix":
        raise RuntimeError("POSIX recording permissions are not applicable on this host; live recording unsupported")
    path = Path(directory)
    if not path.is_absolute() or not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(path)):
        raise ValueError("record directory must be an absolute FreeSWITCH-safe path")
    if create:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Reject aliases (including symlinked parents), not just an unsafe final mode.
    if path.resolve(strict=True) != path:
        raise PermissionError("record directory must not contain symlinks or traversal")
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700:
        raise PermissionError("record directory must be private (0700)")
    return path


def prepare_recording(directory, session_uuid, *, prefix=""):
    """Reserve a private regular file before any FreeSWITCH write; never overwrite."""
    directory = require_private_directory(directory, create=True)
    if prefix not in ("", "call_"):
        raise ValueError("invalid recording prefix")
    path = directory / (prefix + str(UUID(session_uuid)) + ".wav")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
            raise PermissionError("recording file must be private (0600)")
    finally:
        os.close(fd)
    return path


def validate_private_recording(path):
    path = Path(path)
    require_private_directory(path.parent)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
        raise PermissionError("recording file must be a private regular file (0600)")
    return wav_duration(path)


def recording_failure_reason(exc, operation):
    code = getattr(exc, "errno", None)
    return operation + ":" + (errno.errorcode.get(code, type(exc).__name__))


def recording_ack(response):
    return isinstance(response, str) and re.match(r"^\+OK(?:\s|$)", response.strip()) is not None
