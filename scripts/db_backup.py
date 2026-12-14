"""D04: SQLite backup, integrity manifest, verification and restore rehearsal.

Operator-facing tool; never talks to the network and never modifies the source
database. Files are created through the D02 private-storage contract (private
0700 parent, 0600 files, no symlinks on POSIX) and published atomically.
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from core.private_storage import checked_path, private_fd, private_parent

FORMAT = "d04-sqlite-backup-v1"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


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


def _check_private_file(path, *, missing_ok=False, strict=True):
    """Reject symlinks/foreign ownership/wrong modes for an existing file."""
    path = checked_path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    if not stat.S_ISREG(info.st_mode):
        raise PermissionError("private file must be regular and not a symlink")
    if strict and os.name == "posix":
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise PermissionError("private file must be owned and mode 0600")
    elif os.name == "posix" and info.st_uid != os.geteuid():
        raise PermissionError("private file must be owned by the process user")
    return path


def _validate_state(state_path):
    state_path = _check_private_file(state_path)
    private_parent(state_path)  # no symlink parents; POSIX parent must be 0700 owned
    for suffix in ("-wal", "-shm", "-journal"):
        # SQLite creates sidecars itself; require no symlinks and same owner.
        _check_private_file(Path(str(state_path) + suffix), missing_ok=True, strict=False)
    return state_path


def _same_target(first, second):
    try:
        return os.path.samefile(first, second)
    except FileNotFoundError:
        return False


def _publish(temp_path, target_path):
    os.replace(temp_path, target_path)
    if os.name == "posix":
        os.chmod(target_path, 0o600)


def _write_manifest(target_path, manifest, *, overwrite):
    target = checked_path(target_path)
    private_parent(target, create=True)
    existing = _check_private_file(target, missing_ok=True)
    if existing is not None and not overwrite:
        raise FileExistsError(f"manifest already exists: {target}")
    fd, temp = tempfile.mkstemp(prefix=".d04-manifest-", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            if os.name == "posix":
                os.fchmod(handle.fileno(), 0o600)
            json.dump(manifest, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        if existing is not None:
            _check_private_file(target)
        _publish(temp, target)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    return target


def backup(state_path, out_path, *, now=None, overwrite=False):
    """Consistent SQLite backup (backup API) with a private SHA-256 manifest.

    Refuses to overwrite the source database, refuses an existing target unless
    `overwrite=True`, and refuses an existing manifest unless `overwrite=True`.
    """
    state_path = _validate_state(state_path)
    out_path = checked_path(out_path)
    if out_path.exists() or _same_target(state_path, out_path):
        if _same_target(state_path, out_path):
            raise ValueError("backup target must not be the source database")
        if out_path.exists() and not overwrite:
            raise FileExistsError(f"backup target already exists: {out_path}")
    if manifest_path(out_path).exists() and not overwrite:
        raise FileExistsError(f"manifest already exists: {manifest_path(out_path)}")
    private_parent(out_path, create=True)
    fd, temp_name = tempfile.mkstemp(prefix=".d04-backup-", suffix=".tmp", dir=out_path.parent)
    os.close(fd)
    temp = Path(temp_name)
    try:
        os.chmod(temp, 0o600)
        source = sqlite3.connect(f"file:{state_path.as_posix()}?mode=ro", uri=True, timeout=30)
        try:
            destination = sqlite3.connect(str(temp))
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
        manifest = {
            "format": FORMAT,
            "created_at": now or datetime.now(timezone.utc).isoformat(),
            "source": str(state_path),
            "backup": str(out_path),
            "sha256": sha256_file(temp),
            "bytes": temp.stat().st_size,
            "integrity": "ok",
            "tables": counts,
        }
        _write_manifest(manifest_path(out_path), manifest, overwrite=overwrite)
        _publish(temp, out_path)
        return manifest
    finally:
        if temp.exists():
            temp.unlink()


def _load_manifest(backup_path):
    path = manifest_path(backup_path)
    problems = []
    if not path.is_file():
        return None, ["manifest missing"]
    _check_private_file(path)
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
    _check_private_file(backup_path)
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
    _check_private_file(backup_path)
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
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            result = backup(args.state, args.out, overwrite=args.overwrite)
        elif args.command == "verify":
            result = verify(args.backup)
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
