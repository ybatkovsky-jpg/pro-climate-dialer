"""D04: SQLite backup, integrity manifest, verification and restore rehearsal.

Operator-facing tool; never talks to the network and never modifies the source
database. `restore-verify` rehearses restoration into an isolated temporary
directory only. Replacing a live database is a documented manual procedure.
"""
import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path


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


def backup(state_path, out_path, *, now=None):
    """Consistent SQLite backup (backup API) with a SHA-256 manifest."""
    state_path = Path(state_path)
    out_path = Path(out_path)
    if not state_path.is_file():
        raise FileNotFoundError(f"state database not found: {state_path}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    temp = out_path.with_name(out_path.name + ".tmp")
    if temp.exists():
        temp.unlink()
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
        temp.unlink(missing_ok=True)
        raise RuntimeError("backup integrity_check failed")
    os.replace(temp, out_path)
    if os.name == "posix":
        os.chmod(out_path, 0o600)
    manifest = {
        "format": "d04-sqlite-backup-v1",
        "created_at": now or datetime.now(timezone.utc).isoformat(),
        "source": str(state_path),
        "backup": str(out_path),
        "sha256": sha256_file(out_path),
        "bytes": out_path.stat().st_size,
        "integrity": "ok",
        "tables": counts,
    }
    manifest_file = manifest_path(out_path)
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True),
                             encoding="utf-8")
    if os.name == "posix":
        os.chmod(manifest_file, 0o600)
    return manifest


def verify(backup_path):
    """Check the manifest checksum, SQLite integrity and table counts."""
    backup_path = Path(backup_path)
    manifest_file = manifest_path(backup_path)
    problems = []
    manifest = None
    if not manifest_file.is_file():
        problems.append("manifest missing")
    else:
        try:
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            problems.append("manifest unreadable")
    if not backup_path.is_file():
        problems.append("backup missing")
        return {"ok": False, "problems": problems}
    actual = sha256_file(backup_path)
    if manifest is not None and manifest.get("sha256") != actual:
        problems.append("sha256 mismatch")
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
    live database are never touched."""
    backup_path = Path(backup_path)
    report = verify(backup_path)
    if not report["ok"]:
        return {"ok": False, "problems": report["problems"]}
    with tempfile.TemporaryDirectory(prefix="d04-restore-", dir=workspace) as temp_dir:
        target = Path(temp_dir) / "restored.sqlite"
        shutil.copyfile(backup_path, target)
        conn = sqlite3.connect(str(target))
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            counts = table_counts(conn)
        finally:
            conn.close()
    ok = integrity == "ok" and counts == report["tables"]
    return {"ok": ok, "isolated": True, "restored_integrity": integrity,
            "tables": counts, "problems": [] if ok else ["restored copy mismatch"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description="D04 SQLite backup and restore verification")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup")
    b.add_argument("--state", required=True)
    b.add_argument("--out", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--backup", required=True)
    r = sub.add_parser("restore-verify")
    r.add_argument("--backup", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            result = backup(args.state, args.out)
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
