"""Private local state. POSIX is the only supported live host.

Reject symlinks in path components and hard links to private files. A trusted
0700 parent prevents other users from replacing a checked SQLite path before
SQLite opens it. Windows checks path type only for offline tests; no ACL claim.
"""
import json
import os
import sqlite3
import stat
import tempfile
from pathlib import Path


def checked_path(value):
    path = Path(value).absolute()
    if ".." in path.parts or any(p.is_symlink() for p in (path, *path.parents)):
        raise PermissionError("private path must not contain symlinks or traversal")
    return path


def private_parent(value, *, create=False):
    path = checked_path(value)
    if create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise PermissionError("private parent must be a directory")
    if os.name == "posix" and (stat.S_IMODE(info.st_mode) != 0o700 or info.st_uid != os.geteuid()):
        raise PermissionError("private parent must be owned and mode 0700")
    return path


def check_fd(fd, *, migrate=False):
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise PermissionError("private file must be regular and have one link")
    if os.name == "posix":
        if info.st_uid != os.geteuid():
            raise PermissionError("private file must be owned by process user")
        if migrate:
            os.fchmod(fd, 0o600)
        elif stat.S_IMODE(info.st_mode) != 0o600:
            raise PermissionError("private file must have mode 0600")


def private_fd(path, flags, *, migrate=False):
    # Inspect untrusted file type without blocking on a FIFO before fstat.
    # O_NONBLOCK has no effect on regular-file reads/writes.
    fd = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0) |
                 getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0), 0o600)
    try:
        check_fd(fd, migrate=migrate)
        return fd
    except BaseException:
        os.close(fd)
        raise


def private_database(value, *, create=False):
    try:
        path = private_parent(value, create=create)
        flags = os.O_RDWR | (os.O_CREAT if create else 0)
        os.close(private_fd(path, flags, migrate=create))
    except FileNotFoundError as exc:
        # Preserve SQLite callers' missing-state contract without creating
        # directories or files on a non-initializing open. Permission and
        # link violations still propagate unchanged.
        raise sqlite3.OperationalError("private database path unavailable") from exc
    # SQLite derives its WAL/journal permissions from the database file. Check
    # existing sidecars too, before handing control to SQLite.
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = checked_path(str(path) + suffix)
        try:
            os.close(private_fd(sidecar, os.O_RDWR, migrate=create))
        except FileNotFoundError:
            pass
    return path


def read_json(value):
    path = private_parent(value)
    with os.fdopen(private_fd(path, os.O_RDONLY), "r", encoding="utf-8") as file:
        return json.load(file)


def write_json(value, data, *, replace=False):
    path = private_parent(value, create=True)
    if not replace:
        with os.fdopen(private_fd(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        return
    # Reject unsafe existing target before atomic replacement. No truncation of
    # old token file on failed serialization or crash before rename.
    try:
        os.close(private_fd(path, os.O_RDONLY))
    except FileNotFoundError:
        pass
    fd, temp = tempfile.mkstemp(prefix=".private-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            check_fd(file.fileno())
            json.dump(data, file, ensure_ascii=False, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
