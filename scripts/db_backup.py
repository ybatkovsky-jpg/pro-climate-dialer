"""D04: SQLite backup, integrity manifest, verification and restore rehearsal.

Operator-facing tool; never talks to the network and never modifies the source
database. Uses the D02 private-storage contract (private 0700 parent, 0600
files, st_nlink == 1, no symlinks on POSIX) and publishes a backup/manifest
pair atomically, refusing to overwrite the source database or its sidecars.
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from core.private_storage import checked_path, private_database, private_fd, private_parent

FORMAT = "d04-sqlite-backup-v1"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SIDECARS = ("-wal", "-shm", "-journal")


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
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


def _same_target(first, second):
    try:
        return os.path.samefile(first, second)
    except FileNotFoundError:
        return False


def _canonical(path):
    return Path(path).resolve()


def _reject_conflicts(out_path, manifest, state_path):
    protected = [state_path] + [Path(str(state_path) + suffix) for suffix in SIDECARS]
    for target in (out_path, manifest):
        for source in protected:
            if _same_target(target, source) or _canonical(target) == _canonical(source):
                raise ValueError(
                    "backup target and manifest must not overlap the source database or its sidecars")


def _lock_path(out_path):
    return Path(str(out_path) + ".lock")


def _acquire_lock(out_path):
    lock = _lock_path(out_path)
    checked_path(lock)
    private_parent(lock, create=True)
    try:
        fd = private_fd(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise RuntimeError(
            f"backup lock already held (concurrent backup or stale lock): {lock}. "
            f"After confirming no backup is running, run: "
            f"python -m scripts.db_backup unlock --out {out_path}") from None
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"pid": os.getpid(),
                   "created_at": datetime.now(timezone.utc).isoformat()}, handle)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    return lock


def unlock(out_path):
    """Remove a stale lock (operator action after confirming no backup runs)."""
    lock = _lock_path(checked_path(out_path))
    if not lock.exists():
        return {"ok": True, "lock": str(lock), "removed": False}
    _require_private(lock)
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
    for prev in stash.values():
        try:
            prev.unlink()
        except OSError:
            pass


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
        if os.name == "posix":
            os.chmod(target, 0o600)
        return
    # No-overwrite publication is atomic: os.link fails if the target exists.
    os.link(temp, target)
    temp.unlink()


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
    published_db = False
    try:
        temp_db = _create_private_temp(out_path.parent, ".d04-backup-")
        source = sqlite3.connect(f"file:{state_path.as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            destination = sqlite3.connect(str(temp_db))
            try:
                source.backup(destination)
                destination.commit()
                integrity = destination.execute("PRAGMA integrity_check").fetchone()[0]
                counts = table_counts(destination)
            finally:
                destination.close()
        finally:
            source.close()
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
        if overwrite:
            # Keep the previous good pair until the new one is fully published.
            stash = _stash_previous(out_path, manifest)
            try:
                _publish(temp_db, out_path, overwrite=True)
                temp_db = None
                published_db = True
                _publish(manifest_temp, manifest, overwrite=True)
                manifest_temp = None
            except BaseException:
                _restore_previous(stash, out_path, manifest)
                raise
            _drop_previous(stash)
        else:
            _publish(temp_db, out_path, overwrite=False)
            temp_db = None
            published_db = True
            try:
                _publish(manifest_temp, manifest, overwrite=False)
                manifest_temp = None
            except BaseException:
                # Keep the pair consistent: remove the backup we just published.
                if published_db:
                    try:
                        out_path.unlink()
                    except OSError:
                        pass
                raise
        return record
    finally:
        for temp in (temp_db, manifest_temp):
            if temp is not None and temp.exists():
                temp.unlink()
        try:
            lock.unlink()
        except OSError:
            pass


def _load_manifest(backup_path):
    path = manifest_path(backup_path)
    problems = []
    if not path.is_file():
        return None, ["manifest missing"]
    try:
        _require_private(path)
    except PermissionError:
        return None, ["manifest is not a private regular file"]
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, ["manifest unreadable"]
    if not isinstance(manifest, dict):
        return None, ["manifest is not an object"]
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
    return manifest, problems


def verify(backup_path):
    """Check manifest integrity, SHA-256, SQLite integrity and table counts."""
    backup_path = checked_path(backup_path)
    manifest, problems = _load_manifest(backup_path)
    if not backup_path.is_file():
        problems.append("backup missing")
        return {"ok": False, "problems": problems}
    try:
        _require_private(backup_path)
    except PermissionError:
        return {"ok": False, "problems": problems + ["backup is not a private regular file"]}
    actual = sha256_file(backup_path)
    if manifest is not None and manifest.get("sha256") != actual:
        problems.append("sha256 mismatch")
    if manifest is not None and manifest.get("bytes") != backup_path.stat().st_size:
        problems.append("size mismatch")
    conn = sqlite3.connect(f"file:{backup_path.as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        counts = table_counts(conn)
    finally:
        conn.close()
    if integrity != "ok":
        problems.append(f"integrity_check: {integrity}")
    if manifest is not None and manifest.get("tables") != counts:
        problems.append("table counts mismatch")
    return {"ok": not problems, "problems": problems, "sha256": actual,
            "integrity": integrity, "tables": counts}


def restore_verify(backup_path, *, workspace=None):
    """Rehearse restoration into a disposable directory; the source DB and the
    live database are never touched. The restored copy's SHA-256 is compared
    with the manifest so in-place content edits are detected too."""
    backup_path = checked_path(backup_path)
    manifest, problems = _load_manifest(backup_path)
    if manifest is None:
        return {"ok": False, "problems": problems or ["manifest invalid"]}
    if problems:
        return {"ok": False, "problems": problems}
    if not backup_path.is_file():
        return {"ok": False, "problems": ["backup missing"]}
    try:
        _require_private(backup_path)
    except PermissionError:
        return {"ok": False, "problems": ["backup is not a private regular file"]}
    with tempfile.TemporaryDirectory(prefix="d04-restore-", dir=workspace) as temp_dir:
        target = Path(temp_dir) / "restored.sqlite"
        digest = hashlib.sha256()
        size = 0
        # Read the verified artifact through one handle: no verify/copy gap.
        with open(backup_path, "rb") as source, open(target, "wb") as destination:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
                size += len(chunk)
                destination.write(chunk)
        problems = []
        if digest.hexdigest() != manifest["sha256"]:
            problems.append("restored sha256 mismatch")
        if size != manifest["bytes"]:
            problems.append("restored size mismatch")
        conn = sqlite3.connect(f"file:{target.as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            counts = table_counts(conn)
        finally:
            conn.close()
        if integrity != "ok":
            problems.append(f"restored integrity_check: {integrity}")
        if counts != manifest["tables"]:
            problems.append("restored table counts mismatch")
        return {"ok": not problems, "isolated": True, "restored_sha256": digest.hexdigest(),
                "restored_integrity": integrity, "tables": counts, "problems": problems}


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
    u = sub.add_parser("unlock",
                       help="remove a stale lock after confirming no backup runs")
    u.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            result = backup(args.state, args.out, overwrite=args.overwrite)
        elif args.command == "verify":
            result = verify(args.backup)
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
