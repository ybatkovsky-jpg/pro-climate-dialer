"""D04: SQLite backup, integrity manifest, verification and restore rehearsal.

Operator-facing tool; never talks to the network and never modifies the source
database. Uses the D02 private-storage contract (private 0700 parent, 0600
files, st_nlink == 1, no symlinks on POSIX) and publishes a backup/manifest
pair with a recoverable publication journal, refusing to overwrite the source database or its sidecars.
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from core.private_storage import checked_path, private_database, private_fd, private_parent, read_json, write_json

FORMAT = "d04-sqlite-backup-v1"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SIDECARS = ("-wal", "-shm", "-journal")


def sha256_file(path):
    digest = hashlib.sha256()
    with os.fdopen(private_fd(checked_path(path), os.O_RDONLY), "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def table_counts(conn):
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()
    counts = {}
    for (name,) in rows:
        quoted = '"' + name.replace('"', '""') + '"'
        counts[name] = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
    return counts


def manifest_path(backup_path):
    return Path(str(backup_path) + ".json")


def _require_private(path, *, missing_ok=False):
    """Validate an existing file through D02: regular, one link, 0600 (POSIX)."""
    path = checked_path(path)
    try:
        fd = private_fd(path, os.O_RDONLY)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    os.close(fd)
    return path


def _validate_state(state_path):
    state_path = checked_path(state_path)
    if not state_path.is_file():
        raise FileNotFoundError(f"state database not found: {state_path}")
    # D02 contract: private parent, regular single-link file, 0600 and sidecars.
    private_database(state_path)
    return state_path



def _identity(info):
    return info.st_dev, info.st_ino


def _fingerprint(info):
    return (*_identity(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _assert_identity(path, expected):
    path = checked_path(path)
    if _identity(path.lstat()) != expected:
        raise PermissionError("private path changed: " + str(path))


def _open_fds():
    """Linux SQLite VFS handles can be observed independently of Python's path."""
    if not Path("/proc/self/fd").is_dir():
        return None
    result = {}
    for entry in Path("/proc/self/fd").iterdir():
        try:
            fd = int(entry.name)
            result[fd] = _identity(os.fstat(fd))
        except (OSError, ValueError):
            continue
    return result


@contextmanager
def _open_source(state_path, expected, parent_identity):
    """Hold the validated inode and check the actual Linux SQLite VFS handle.

    On Windows an open ordinary file handle prevents replacement; path and
    directory identity are also rechecked. Do not copy a live SQLite main
    file alone: the backup API must include committed WAL transactions.
    """
    fd = private_fd(private_parent(state_path), os.O_RDONLY)
    conn = None
    try:
        if _identity(os.fstat(fd)) != expected:
            raise PermissionError("source database changed before SQLite open")
        _assert_identity(state_path.parent, parent_identity)
        _assert_identity(state_path, expected)
        private_database(state_path)
        before = _open_fds()
        conn = sqlite3.connect(state_path.as_uri() + "?mode=ro", uri=True, timeout=30)
        _assert_identity(state_path, expected)
        _assert_identity(state_path.parent, parent_identity)
        if before is not None:
            after = _open_fds()
            if not any(identity == expected and before.get(number) != expected
                       for number, identity in after.items()):
                raise PermissionError("SQLite source handle does not match validated inode")
        yield conn
        _assert_identity(state_path, expected)
        _assert_identity(state_path.parent, parent_identity)
    finally:
        if conn is not None:
            conn.close()
        os.close(fd)


def _copy_verified(source, target, expected):
    """Hash the bytes actually copied, not a previous open of the source."""
    digest = hashlib.sha256()
    with os.fdopen(private_fd(checked_path(source), os.O_RDONLY), "rb") as src:
        with os.fdopen(private_fd(checked_path(target), os.O_WRONLY), "wb") as dst:
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(chunk)
                dst.write(chunk)
            dst.flush()
            os.fsync(dst.fileno())
        _assert_identity(source, _identity(os.fstat(src.fileno())))
    if digest.hexdigest() != expected:
        raise ValueError("publication artifact changed during recovery copy")
    return _identity(target.lstat())


def _same_target(first, second):
    try:
        return os.path.samefile(first, second)
    except FileNotFoundError:
        return False


def _canonical(path):
    return Path(path).resolve()


def _reject_conflicts(out_path, manifest, state_path):
    protected = [state_path] + [Path(str(state_path) + suffix) for suffix in SIDECARS]
    for target in (out_path, manifest, _lock_path(out_path), _journal_path(out_path),
                   _guard_path(out_path), Path(str(out_path) + '.prev'), Path(str(manifest) + '.prev')):
        for source in protected:
            if _same_target(target, source) or _canonical(target) == _canonical(source):
                raise ValueError(
                    "backup target and manifest must not overlap the source database or its sidecars")


def _lock_path(out_path):
    return Path(str(out_path) + ".lock")


def _guard_path(out_path):
    return Path(str(out_path) + ".guard")


@contextmanager
def _guard(out_path):
    """Stable kernel-locked inode; never unlink this guard.

    All cooperating backup, repair and unlock processes must acquire the
    same guard before touching the removable marker. Process death releases
    the OS lock, but leaves the marker for explicit operator reconciliation.
    """
    path = private_parent(_guard_path(out_path), create=True)
    fd = private_fd(path, os.O_CREAT | os.O_RDWR)
    try:
        try:
            if os.name == "posix":
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            elif os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                raise RuntimeError("unsupported backup lock platform")
        except OSError as exc:
            raise RuntimeError("backup lock is held by an active process") from exc
        info = os.fstat(fd)
        if info.st_size != 0:
            raise PermissionError("backup guard must be an empty lock file")
        identity = _identity(info)
        _assert_identity(path, identity)
        yield path, identity
    finally:
        # Closing the descriptor releases the kernel lock even after failure.
        os.close(fd)


def _pid_alive(pid):
    """Conservative legacy-marker check; never signal/terminate on Windows."""
    if type(pid) is not int or not 1 <= pid <= 2**31 - 1:
        raise ValueError("invalid backup lock PID")
    if os.name == "posix":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            if ctypes.get_last_error() == 87:  # ERROR_INVALID_PARAMETER
                return False
            return True  # inaccessible or unknown: fail closed
        try:
            return kernel.WaitForSingleObject(handle, 0) != 0
        finally:
            kernel.CloseHandle(handle)
    return True


class _HeldLock:
    def __init__(self, path, identity, guard_context, guard):
        self.path = path
        self.identity = identity
        self.guard_context = guard_context
        self.guard = guard

    def assert_owned(self):
        _assert_identity(*self.guard)
        _assert_identity(self.path, self.identity)

    def release(self):
        try:
            self.assert_owned()
            self.path.unlink()
        finally:
            self.guard_context.__exit__(None, None, None)


def _acquire_lock(out_path):
    lock = _lock_path(out_path)
    checked_path(lock)
    private_parent(lock, create=True)
    context = _guard(out_path)
    guard = context.__enter__()
    try:
        if os.path.lexists(lock):
            raise RuntimeError(
                f"backup lock already held (concurrent backup or stale lock): {lock}. "
                f"Run python -m scripts.db_backup unlock --out {out_path} "
                "after confirming the process stopped")
        # The permanent guard serializes all cooperating creators. Publish
        # complete JSON atomically so a crash during serialization cannot
        # leave an undecodable owner marker that blocks unlock forever.
        write_json(lock, {"pid": os.getpid(),
                          "created_at": datetime.now(timezone.utc).isoformat()}, replace=True)
        _sync_directory(lock.parent)
        fd = private_fd(lock, os.O_RDONLY)
        try:
            identity = _identity(os.fstat(fd))
        finally:
            os.close(fd)
        return _HeldLock(lock, identity, context, guard)
    except BaseException:
        context.__exit__(None, None, None)
        raise


def unlock(out_path):
    """Only remove a dead process marker under the same kernel lock as backup."""
    out_path = checked_path(out_path)
    lock = _lock_path(out_path)
    with _guard(out_path) as guard:
        try:
            fd = private_fd(checked_path(lock), os.O_RDONLY)
        except FileNotFoundError:
            return {"ok": True, "lock": str(lock), "removed": False}
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            identity = _identity(os.fstat(handle.fileno()))
            record = json.load(handle)
            if not isinstance(record, dict) or _pid_alive(record.get("pid")):
                raise RuntimeError("backup lock belongs to an active or unknown process")
            _assert_identity(lock, identity)
        # Windows does not permit unlinking an ordinary open handle. The
        # permanent guard remains held across close, identity check, unlink.
        _assert_identity(*guard)
        _assert_identity(lock, identity)
        lock.unlink()
        return {"ok": True, "lock": str(lock), "removed": True}


def _stash_previous(out_path, manifest):
    stash = {}
    for target in (out_path, manifest):
        if not target.exists():
            continue
        prev = Path(str(target) + ".prev")
        if prev.exists():
            raise RuntimeError(
                f"stale previous backup exists: {prev}; inspect and remove it manually")
        os.replace(target, prev)
        stash[target] = prev
    return stash


def _restore_previous(stash, out_path, manifest):
    for target in (out_path, manifest):
        prev = stash.get(target)
        if prev is not None:
            os.replace(prev, target)
        else:
            try:
                target.unlink()
            except OSError:
                pass


def _drop_previous(stash):
    # A failed cleanup must preserve the journal for a subsequent repair.
    for prev in stash.values():
        prev.unlink(missing_ok=True)


def _create_private_temp(parent, prefix):
    while True:
        candidate = parent / (prefix + uuid4().hex + ".tmp")
        try:
            fd = private_fd(candidate, os.O_CREAT | os.O_EXCL | os.O_RDWR)
        except FileExistsError:
            continue
        os.close(fd)
        return candidate


def _write_manifest_temp(path, manifest):
    fd = private_fd(path, os.O_WRONLY)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _publish(temp, target, *, overwrite):
    if overwrite:
        os.replace(temp, target)
        return
    # No-overwrite publication is atomic: os.link fails if the target exists.
    os.link(temp, target)
    temp.unlink()



def _journal_path(out_path):
    return Path(str(out_path) + ".pending")


def _previous_paths(out_path):
    return (Path(str(out_path) + ".prev"), Path(str(manifest_path(out_path)) + ".prev"))


def _sync_directory(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _sync_file(path):
    fd = private_fd(path, os.O_RDWR)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _pending(out_path):
    return any(os.path.lexists(p) for p in (_journal_path(out_path), *_previous_paths(out_path)))


def _digest_matches(path, digest):
    if not os.path.lexists(path):
        return False
    _require_private(path)
    return sha256_file(path) == digest


def _repair_stage_paths(out_path, temps):
    """Stable scratch names owned by this exact publication journal."""
    names = [name.removeprefix(prefix).removesuffix(".tmp")
             for name, prefix in zip(temps, (".d04-backup-", ".d04-manifest-"))]
    return tuple(out_path.parent / (".d04-repair-" + role + "-" + token + ".tmp")
                 for role, token in zip(("db", "manifest"), names))


def _journal(out_path):
    value = read_json(_journal_path(out_path))
    if not isinstance(value, dict) or set(value) != {"version", "target", "source", "new", "old", "temps"}:
        raise ValueError("invalid publication journal")
    if value["version"] != 1 or value["target"] != str(out_path):
        raise ValueError("publication journal target mismatch")
    source = checked_path(value["source"])
    _reject_conflicts(out_path, manifest_path(out_path), source)
    for pair in (value["new"], value["old"]):
        if pair is None and pair is value["old"]:
            continue
        if not isinstance(pair, list) or len(pair) != 2 or not all(
                isinstance(v, str) and SHA256_RE.fullmatch(v) for v in pair):
            raise ValueError("invalid journal digest")
    if value["new"] is None:
        raise ValueError("missing new publication digest")
    temps = value["temps"]
    if not isinstance(temps, list) or len(temps) != 2:
        raise ValueError("invalid publication temp paths")
    for name, prefix in zip(temps, ("backup", "manifest")):
        if not isinstance(name, str) or not re.fullmatch(r"\.d04-" + prefix + r"-[0-9a-f]{32}\.tmp", name):
            raise ValueError("invalid publication temp name")
        candidate = out_path.parent / name
        if any(_same_target(candidate, item) or _canonical(candidate) == _canonical(item)
               for item in (source, *(Path(str(source) + suffix) for suffix in SIDECARS))):
            raise ValueError("publication temp overlaps source")
    protected = (source, *(Path(str(source) + suffix) for suffix in SIDECARS),
                 out_path, manifest_path(out_path), _lock_path(out_path),
                 _guard_path(out_path), _journal_path(out_path), *_previous_paths(out_path),
                 *(out_path.parent / name for name in temps))
    for candidate in _repair_stage_paths(out_path, temps):
        if any(_same_target(candidate, item) or _canonical(candidate) == _canonical(item)
               for item in protected):
            raise ValueError("repair scratch overlaps protected artifact")
    return value


def _verify_candidate(db_path, json_path, out_path):
    """Validate actual candidate bytes against the original manifest, never mint one."""
    with tempfile.TemporaryDirectory(prefix="d04-repair-") as directory:
        copy = Path(directory) / "candidate.sqlite"
        for source, dest in ((db_path, copy), (json_path, manifest_path(copy))):
            with os.fdopen(private_fd(source, os.O_RDONLY), "rb") as src:
                with os.fdopen(private_fd(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY), "wb") as dst:
                    while chunk := src.read(1024 * 1024):
                        dst.write(chunk)
        record = read_json(manifest_path(copy))
        if record.get("backup") != str(out_path):
            raise ValueError("candidate manifest target mismatch")
        result = verify(copy)
        if not result["ok"]:
            raise ValueError("candidate pair failed verification: " + "; ".join(result["problems"]))


def _normalize_link_publication(target, temp, expected, lock):
    """Recover precisely the two names created by an interrupted os.link.

    This is NOT a general relaxation of private_fd's one-link invariant.
    Both journal-owned names must refer to the same regular private inode,
    with exactly two links and the journaled digest; any third link fails.
    """
    if not os.path.lexists(target) or not os.path.lexists(temp):
        return
    target, temp = checked_path(target), checked_path(temp)
    info = target.lstat()
    other = temp.lstat()
    if _identity(info) != _identity(other):
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 2 or other.st_nlink != 2:
        raise PermissionError("unexpected publication links")
    if os.name == "posix" and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600):
        raise PermissionError("publication inode is not private")
    fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as source:
        actual = os.fstat(source.fileno())
        if _identity(actual) != _identity(info) or actual.st_nlink != 2:
            raise PermissionError("publication inode changed")
        digest = hashlib.sha256()
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
        if digest.hexdigest() != expected:
            raise ValueError("publication artifact digest mismatch")
    if lock is not None:
        lock.assert_owned()
    _assert_identity(target, _identity(info))
    _assert_identity(temp, _identity(info))
    if target.lstat().st_nlink != 2 or temp.lstat().st_nlink != 2:
        raise PermissionError("publication links changed")
    temp.unlink()
    _sync_directory(target.parent)
    _require_private(target)


def _recover_locked(out_path, *, prefer_previous=False, lock=None):
    """Recover using the pre-publication journal. Caller owns the target lock."""
    manifest = manifest_path(out_path)
    journal = _journal(out_path)
    previous = _previous_paths(out_path)
    temps = tuple(out_path.parent / name for name in journal["temps"])
    targets = (out_path, manifest)
    # First-publication link/unlink can be interrupted between the two
    # syscalls. Validate all ordinary artifacts before normalizing links.
    for i in range(2):
        allowed = {journal["new"][i]}
        if journal["old"] is not None:
            allowed.add(journal["old"][i])
        for path in (targets[i], previous[i], temps[i]):
            if not os.path.lexists(path):
                continue
            if (journal["old"] is None and path in (targets[i], temps[i])
                    and os.path.lexists(targets[i]) and os.path.lexists(temps[i])
                    and _same_target(targets[i], temps[i])):
                # Normalization below checks digest and exact link count.
                continue
            _require_private(path)
            if sha256_file(path) not in allowed:
                raise ValueError("publication artifact digest mismatch")
    if journal["old"] is None:
        for i in range(2):
            _normalize_link_publication(targets[i], temps[i], journal["new"][i], lock)
    # Reject unexpected bytes before mutating anything. Never overwrite an
    # unrelated or tampered artifact even when the other generation is valid.
    for i in range(2):
        allowed = {journal["new"][i]}
        if journal["old"] is not None:
            allowed.add(journal["old"][i])
        for path in (targets[i], previous[i], temps[i]):
            if os.path.lexists(path):
                _require_private(path)
                if sha256_file(path) not in allowed:
                    raise ValueError("publication artifact digest mismatch")
    def locate(digests):
        if digests is None:
            return None
        found = [next((p for p in choices if _digest_matches(p, digest)), None)
                 for choices, digest in zip(zip(targets, previous, temps), digests)]
        return found if all(found) else None

    new, old = locate(journal["new"]), locate(journal["old"])
    # Overwrites roll back to the previously verified generation unless the
    # new pair is already fully committed. First publications roll forward.
    committed = all(_digest_matches(p, h) for p, h in zip(targets, journal["new"]))
    chosen = old if old and (prefer_previous or not committed) else new
    if chosen is None:
        raise ValueError("no complete journaled publication generation")
    expected = journal["old" if chosen is old else "new"]
    staged = []
    identities = []
    stage_paths = _repair_stage_paths(out_path, journal["temps"])
    # Scratch is never a recovery candidate. A killed repair may leave a
    # partial copy, but its exact journal-owned names are recoverable.
    for temp in stage_paths:
        if os.path.lexists(temp):
            _require_private(temp)
    try:
        if lock is not None:
            lock.assert_owned()
        for temp in stage_paths:
            temp.unlink(missing_ok=True)
        # Stage BOTH candidates before touching either target. Validate the
        # exact bytes copied against the pre-publication journal.
        for source, digest, temp in zip(chosen, expected, stage_paths):
            fd = private_fd(temp, os.O_CREAT | os.O_EXCL | os.O_RDWR)
            os.close(fd)
            staged.append(temp)
            identities.append(_copy_verified(source, temp, digest))
        _verify_candidate(*staged, out_path)
        for temp, identity, digest in zip(staged, identities, expected):
            _assert_identity(temp, identity)
            if sha256_file(temp) != digest:
                raise ValueError("staged recovery artifact changed")
        for i, (temp, target) in enumerate(zip(staged, targets)):
            if lock is not None:
                lock.assert_owned()
            if _digest_matches(target, expected[i]):
                continue
            _assert_identity(temp, identities[i])
            os.replace(temp, target)
            _sync_directory(out_path.parent)
        _verify_candidate(*targets, out_path)
        if not all(_digest_matches(path, digest) for path, digest in zip(targets, expected)):
            raise ValueError("recovered pair differs from publication journal")
    finally:
        for temp in staged:
            temp.unlink(missing_ok=True)
    if lock is not None:
        lock.assert_owned()
    for path in (*previous, *temps):
        path.unlink(missing_ok=True)
    _sync_directory(out_path.parent)
    _journal_path(out_path).unlink()
    _sync_directory(out_path.parent)
    return {"ok": True, "repaired": True, "generation": "previous" if chosen is old else "new"}


def repair(out_path):
    """Explicit offline repair; never bypass an existing lock."""
    out_path = checked_path(out_path)
    lock = _acquire_lock(out_path)
    try:
        lock.assert_owned()
        if not _pending(out_path):
            result = verify(out_path)
            return {**result, "repaired": False}
        if not _journal_path(out_path).exists():
            raise ValueError("orphan previous files without publication journal")
        return _recover_locked(out_path, lock=lock)
    finally:
        lock.release()


def backup(state_path, out_path, *, now=None, overwrite=False):
    """Consistent SQLite backup (backup API) with a private SHA-256 manifest."""
    state_path = checked_path(state_path)
    if not state_path.is_file():
        raise FileNotFoundError(f"state database not found: {state_path}")
    out_path = checked_path(out_path)
    manifest = manifest_path(out_path)
    checked_path(manifest)
    _reject_conflicts(out_path, manifest, state_path)
    state_path = _validate_state(state_path)
    source_identity = _identity(state_path.lstat())
    source_parent_identity = _identity(state_path.parent.lstat())
    if not overwrite:
        _require_private(out_path, missing_ok=True)
        _require_private(manifest, missing_ok=True)
        if out_path.exists() or manifest.exists():
            raise FileExistsError(f"backup or manifest already exists: {out_path}")
    else:
        _require_private(out_path, missing_ok=True)
        _require_private(manifest, missing_ok=True)
    private_parent(out_path, create=True)
    lock = _acquire_lock(out_path)
    temp_db = manifest_temp = None
    journal_written = False
    try:
        if _pending(out_path):
            raise RuntimeError("incomplete publication; run repair")
        old = None
        if out_path.exists() or manifest.exists():
            if not overwrite:
                raise FileExistsError("backup or manifest already exists")
            if not verify(out_path)["ok"]:
                raise ValueError("previous pair is not verified")
            old = [sha256_file(out_path), sha256_file(manifest)]
        temp_db = _create_private_temp(out_path.parent, ".d04-backup-")
        with _open_source(state_path, source_identity, source_parent_identity) as source:
            destination = sqlite3.connect(str(temp_db))
            try:
                source.backup(destination)
                destination.commit()
                integrity = destination.execute("PRAGMA integrity_check").fetchone()[0]
                counts = table_counts(destination)
            finally:
                destination.close()
        if integrity != "ok":
            raise RuntimeError("backup integrity_check failed")
        record = {
            "format": FORMAT,
            "created_at": now or datetime.now(timezone.utc).isoformat(),
            "source": str(state_path),
            "backup": str(out_path),
            "sha256": sha256_file(temp_db),
            "bytes": temp_db.stat().st_size,
            "integrity": "ok",
            "tables": counts,
        }
        manifest_temp = _create_private_temp(out_path.parent, ".d04-manifest-")
        _write_manifest_temp(manifest_temp, record)
        _sync_file(temp_db)
        lock.assert_owned()
        write_json(_journal_path(out_path), {
            "version": 1, "target": str(out_path), "source": str(state_path),
            "old": old, "new": [record["sha256"], sha256_file(manifest_temp)],
            "temps": [temp_db.name, manifest_temp.name],
        }, replace=True)
        journal_written = True
        _sync_directory(out_path.parent)
        try:
            lock.assert_owned()
            if overwrite:
                _stash_previous(out_path, manifest)
                _sync_directory(out_path.parent)
            lock.assert_owned()
            _publish(temp_db, out_path, overwrite=overwrite)
            _sync_directory(out_path.parent)
            lock.assert_owned()
            _publish(manifest_temp, manifest, overwrite=overwrite)
            _sync_directory(out_path.parent)
        except BaseException:
            if old is not None:
                _recover_locked(out_path, prefer_previous=True, lock=lock)
                journal_written = False
            raise
        lock.assert_owned()
        _verify_candidate(out_path, manifest, out_path)
        _drop_previous(dict(zip((out_path, manifest), _previous_paths(out_path))))
        _sync_directory(out_path.parent)
        _journal_path(out_path).unlink()
        journal_written = False
        _sync_directory(out_path.parent)
        return record
    finally:
        if not journal_written and not _pending(out_path):
            for temp in (temp_db, manifest_temp):
                if temp is not None:
                    temp.unlink(missing_ok=True)
        lock.release()


def _load_manifest(backup_path):
    path = manifest_path(backup_path)
    problems = []
    try:
        with os.fdopen(private_fd(private_parent(path), os.O_RDONLY), "r", encoding="utf-8") as handle:
            opened = os.fstat(handle.fileno())
            named = checked_path(path).lstat()
            # Windows CRT fstat and native pathname stat can expose different
            # timestamp precision. Compare metadata within each API, and
            # cross-check identity/size between the descriptor and pathname.
            if (_identity(opened), opened.st_size) != (_identity(named), named.st_size):
                return None, ["manifest changed during inspection"], None
            fingerprint = _fingerprint(named)
            fd_fingerprint = _fingerprint(opened)
            manifest = json.load(handle)
            if (_fingerprint(os.fstat(handle.fileno())) != fd_fingerprint
                    or _fingerprint(checked_path(path).lstat()) != fingerprint):
                return None, ["manifest changed during inspection"], None
    except FileNotFoundError:
        return None, ["manifest missing"], None
    except PermissionError:
        return None, ["manifest is not a private regular file"], None
    except (OSError, ValueError):
        return None, ["manifest unreadable"], None
    if not isinstance(manifest, dict):
        return None, ["manifest is not an object"], None
    if manifest.get("format") != FORMAT:
        problems.append("unexpected manifest format")
    if not (isinstance(manifest.get("sha256"), str)
            and SHA256_RE.match(manifest["sha256"])):
        problems.append("manifest sha256 invalid")
    if not (isinstance(manifest.get("bytes"), int) and manifest["bytes"] > 0):
        problems.append("manifest bytes invalid")
    tables = manifest.get("tables")
    if not (isinstance(tables, dict)
            and all(isinstance(k, str) and isinstance(v, int) and v >= 0
                    for k, v in tables.items())):
        problems.append("manifest tables invalid")
    if manifest.get("integrity") != "ok":
        problems.append("manifest integrity field invalid")
    return manifest, problems, fingerprint


def _inspect_snapshot(backup_path, *, workspace=None, restored=False):
    """Hash and inspect the same private snapshot, never reopen the input path."""
    backup_path = checked_path(backup_path)
    if _pending(backup_path):
        return {"ok": False, "problems": ["incomplete publication; run repair"]}
    manifest, problems, manifest_fingerprint = _load_manifest(backup_path)
    if problems and restored:
        return {"ok": False, "problems": problems}
    digest = hashlib.sha256()
    size = 0
    try:
        source_fd = private_fd(private_parent(backup_path), os.O_RDONLY)
    except FileNotFoundError:
        return {"ok": False, "problems": problems + ["backup missing"]}
    except PermissionError:
        return {"ok": False, "problems": problems + ["backup is not a private regular file"]}
    with os.fdopen(source_fd, "rb") as source:
        opened = os.fstat(source.fileno())
        try:
            named = checked_path(backup_path).lstat()
        except OSError:
            return {"ok": False, "problems": problems + ["backup path changed during inspection"]}
        if (_identity(opened), opened.st_size) != (_identity(named), named.st_size):
            return {"ok": False, "problems": problems + ["backup path changed during inspection"]}
        backup_fingerprint = _fingerprint(named)
        backup_fd_fingerprint = _fingerprint(opened)
        with tempfile.TemporaryDirectory(prefix="d04-restore-", dir=workspace) as temp_dir:
            target = Path(temp_dir) / "restored.sqlite"
            with os.fdopen(private_fd(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY), "wb") as destination:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
                    size += len(chunk)
                    destination.write(chunk)
            actual = digest.hexdigest()
            prefix = "restored " if restored else ""
            if manifest is not None and manifest.get("sha256") != actual:
                problems.append(prefix + "sha256 mismatch")
            if manifest is not None and manifest.get("bytes") != size:
                problems.append(prefix + "size mismatch")
            # Immutable isolated copy: ignore external WAL/SHM and URI metacharacters.
            try:
                conn = sqlite3.connect(target.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=30)
                try:
                    integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
                    counts = table_counts(conn)
                finally:
                    conn.close()
            except sqlite3.DatabaseError:
                return {"ok": False, "problems": problems + ["SQLite snapshot unreadable"]}
            if integrity != "ok":
                problems.append(prefix + "integrity_check: " + integrity)
            if manifest is not None and manifest.get("tables") != counts:
                problems.append(prefix + "table counts mismatch")
            # The input may have been replaced while reading. Refuse to certify
            # a pathname which no longer denotes the inspected descriptor.
            try:
                current = checked_path(backup_path).lstat()
                original = os.fstat(source.fileno())
                if (_fingerprint(current) != backup_fingerprint
                        or _fingerprint(original) != backup_fd_fingerprint):
                    problems.append("backup path changed during inspection")
            except OSError:
                problems.append("backup path changed during inspection")
            if manifest_fingerprint is not None:
                try:
                    current_manifest = checked_path(manifest_path(backup_path)).lstat()
                    if _fingerprint(current_manifest) != manifest_fingerprint:
                        problems.append("manifest changed during inspection")
                except OSError:
                    problems.append("manifest changed during inspection")
            if _pending(backup_path):
                problems.append("incomplete publication; run repair")
            if restored:
                return {"ok": not problems, "isolated": True, "restored_sha256": actual,
                        "restored_integrity": integrity, "tables": counts, "problems": problems}
            return {"ok": not problems, "problems": problems, "sha256": actual,
                    "integrity": integrity, "tables": counts}


def verify(backup_path):
    """Check manifest, SHA-256 and SQLite against a single descriptor snapshot."""
    return _inspect_snapshot(backup_path)


def restore_verify(backup_path, *, workspace=None):
    """Rehearse restoration without changing either source or backup."""
    return _inspect_snapshot(backup_path, workspace=workspace, restored=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="D04 SQLite backup and restore verification")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--state", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--overwrite", action="store_true",
                   help="replace an existing backup and manifest")
    v = sub.add_parser("verify")
    v.add_argument("--backup", required=True)
    r = sub.add_parser("restore-verify")
    r.add_argument("--backup", required=True)
    repair_parser = sub.add_parser("repair", help="recover a journaled incomplete publication")
    repair_parser.add_argument("--out", required=True)
    u = sub.add_parser("unlock",
                       help="remove a stale lock after confirming no backup runs")
    u.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            result = backup(args.state, args.out, overwrite=args.overwrite)
        elif args.command == "verify":
            result = verify(args.backup)
        elif args.command == "repair":
            result = repair(args.out)
        elif args.command == "unlock":
            result = unlock(args.out)
        else:
            result = restore_verify(args.backup)
    except Exception as exc:  # CLI reports JSON even on failure
        print(json.dumps({"ok": False, "error": type(exc).__name__, "detail": str(exc)},
                         ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
