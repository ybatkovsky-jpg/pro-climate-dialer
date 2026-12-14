"""D04: offline deployment preflight. Never prints secret values.

The checks are read-only and safe on a staging host: they only open existing
state, verify permissions and report. Creating a database, restoring a backup
or changing production state is an operator procedure (docs/D04_DEPLOY.md).
"""
import json
import os
import shutil
import sqlite3
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import secret_config
from .private_storage import checked_path, private_parent

APP_VERSION = "8.0.0"
REQUIRED_SECRETS = ("ESL_PASSWORD", "API_KEY", "YANDEX_API_KEY")
DEFAULT_MIN_DISK_MB = 256
REQUIRED_TABLES = frozenset({
    "calls", "contact_opt_out", "crm_outbox", "crm_recordings", "deals",
    "def_codes", "messages", "outbound_phone_attempts", "outbound_queue_jobs",
    "outbound_queue_runtime", "outbound_reconciliation_audit", "outbound_session",
    "recording_health", "voice_budget_call", "voice_budget_period",
    "voice_cost_session", "voice_tariff",
})


def _check(checks, name, ok, detail):
    checks.append({"name": name, "ok": bool(ok), "detail": detail})
    return ok


def _database_check(path):
    try:
        checked_path(path)
        private_parent(path)
    except (PermissionError, FileNotFoundError):
        return False, "private state path rejected (symlink, traversal or permissions)"
    if not path.is_file():
        return False, "state database file not found"
    if os.name == "posix":
        info = path.stat()
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            return False, "state database must be owned and mode 0600"
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        if not row or row[0] != "ok":
            return False, f"integrity_check failed: {row[0] if row else None}"
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    missing = sorted(REQUIRED_TABLES - tables)
    if missing:
        return False, "missing tables: " + ",".join(missing)
    return True, "integrity ok, required schema present"


def _record_dir_check(path):
    if not path.is_dir():
        return False, "record directory does not exist"
    if os.name == "posix":
        info = path.stat()
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            return False, "record directory must be owned and mode 0700"
    if not os.access(path, os.W_OK):
        return False, "record directory is not writable"
    return True, "writable" + (", mode 0700" if os.name == "posix" else "")


def preflight(environ=None, *, state_db, record_dir, min_disk_mb=DEFAULT_MIN_DISK_MB):
    """Run deployment preflight checks and return a JSON-serializable report."""
    env = dict(os.environ if environ is None else environ)
    checks = []
    _check(checks, "python_version", sys.version_info >= (3, 12),
           f"{sys.version_info.major}.{sys.version_info.minor}")
    invalid = []
    for name in REQUIRED_SECRETS:
        try:
            secret_config.require_secret(name, env.get(name))
        except RuntimeError:
            invalid.append(name)
    _check(checks, "secrets", not invalid,
           "all required secrets present and non-default" if not invalid
           else "missing or default: " + ",".join(invalid))
    try:
        secret_config.require_loopback(env.get("ESL_HOST", "127.0.0.1"))
        _check(checks, "esl_loopback", True, env.get("ESL_HOST", "127.0.0.1"))
    except ValueError:
        _check(checks, "esl_loopback", False, "ESL_HOST must be a numeric loopback address")
    state_path = Path(state_db)
    if not state_path.parent.is_dir():
        _check(checks, "state_db", False, "state directory does not exist")
    else:
        try:
            ok, detail = _database_check(state_path)
        except sqlite3.Error as exc:
            ok, detail = False, type(exc).__name__
        _check(checks, "state_db", ok, detail)
    check_dir = Path(record_dir)
    _check(checks, "record_dir", *_record_dir_check(check_dir))
    try:
        usage = shutil.disk_usage(check_dir if check_dir.is_dir() else check_dir.parent)
        free_mb = usage.free // (1024 * 1024)
        _check(checks, "disk_free", free_mb >= min_disk_mb,
               f"{free_mb} MiB free, need {min_disk_mb} MiB")
    except OSError as exc:
        _check(checks, "disk_free", False, type(exc).__name__)
    report = {
        "ok": all(c["ok"] for c in checks),
        "version": APP_VERSION,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "checks": checks,
    }
    return report


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="D04 offline deployment preflight")
    parser.add_argument("--state", required=True, help="path to dialer SQLite database")
    parser.add_argument("--record-dir", required=True, help="private recording directory")
    parser.add_argument("--min-disk-mb", type=int, default=DEFAULT_MIN_DISK_MB)
    args = parser.parse_args(argv)
    report = preflight(state_db=args.state, record_dir=args.record_dir,
                       min_disk_mb=args.min_disk_mb)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
