"""D04: offline deployment preflight. Never prints secret values.

The checks are read-only and safe on a staging host: they only open existing
state, verify permissions and report. Creating a database, restoring a backup
or changing production state is an operator procedure (docs/D04_DEPLOY.md).

Schema contract: BASE_TABLES/columns/indexes/triggers are what init_db must
provide before the application starts; READY_* additionally covers state that
the middleware creates during startup (durable outbound circuit).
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
from .private_storage import checked_path, private_parent, private_database

APP_VERSION = "8.0.0"
REQUIRED_SECRETS = ("ESL_PASSWORD", "API_KEY", "YANDEX_API_KEY")
DEFAULT_MIN_DISK_MB = 256

BASE_TABLES = frozenset({
    "calls", "contact_opt_out", "crm_outbox", "crm_recordings", "deals",
    "def_codes", "messages", "outbound_phone_attempts", "outbound_queue_jobs",
    "outbound_queue_runtime", "outbound_reconciliation_audit", "outbound_session",
    "recording_health", "voice_budget_call", "voice_budget_period",
    "voice_cost_session", "voice_tariff",
})
READY_EXTRA_TABLES = frozenset({"outbound_circuit"})
REQUIRED_TABLES = BASE_TABLES | READY_EXTRA_TABLES

REQUIRED_COLUMNS = {
    "calls": ("call_id", "phone", "status", "outcome", "recording_path",
              "recording_error", "ttfa_ms", "turns"),
    "outbound_session": ("slot", "session_uuid", "phase", "phone", "scenario",
                         "budget_period", "tariff_revision", "reserved_micro"),
    "outbound_queue_jobs": ("job_id", "phone", "phone_key", "attempt", "status",
                            "session_uuid"),
    "outbound_circuit": ("id", "failures", "paused_reason"),
    "recording_health": ("id", "failures", "consecutive"),
    "crm_outbox": ("id", "session_uuid", "operation", "state", "remote_id"),
    "deals": ("bitrix_deal_id", "phone", "status", "callback_at"),
    "messages": ("deal_id", "phone", "text"),
    "def_codes": ("def_code", "route"),
    "voice_budget_period": ("period", "limit_micro"),
    "voice_budget_call": ("session_id", "period", "reserved_micro", "settled_micro"),
}
REQUIRED_INDEXES = frozenset({
    "idx_calls_deal_id", "idx_calls_phone", "idx_calls_status",
    "idx_crm_outbox_state", "idx_deals_bitrix_id", "idx_deals_callback",
    "idx_deals_phone", "idx_deals_status", "idx_def_codes_code",
    "idx_messages_deal_id", "outbound_queue_open_phone",
    "outbound_queue_single_claim",
})
# Definitions, not just names: a tampered index on the wrong column fails.
REQUIRED_INDEX_SQL = {
    "idx_calls_phone": "on calls(phone)",
    "idx_calls_deal_id": "on calls(deal_id)",
    "idx_calls_status": "on calls(status)",
    "idx_deals_phone": "on deals(phone)",
    "idx_deals_bitrix_id": "on deals(bitrix_deal_id)",
    "idx_deals_status": "on deals(status)",
    "idx_deals_callback": "on deals(callback_at)",
    "idx_messages_deal_id": "on messages(deal_id)",
    "idx_def_codes_code": "on def_codes(def_code)",
    "idx_crm_outbox_state": "on crm_outbox(state,id)",
    "outbound_queue_open_phone":
        "unique index outbound_queue_open_phone on outbound_queue_jobs(phone_key) "
        "where status in ('pending','scheduled','in_progress')",
    "outbound_queue_single_claim":
        "unique index outbound_queue_single_claim on outbound_queue_jobs(status) "
        "where status='in_progress'",
}
REQUIRED_TRIGGERS = frozenset({"recording_health_after_call"})
REQUIRED_TRIGGER_SQL = {
    "recording_health_after_call":
        "after insert on calls when new.recording_error<>'' or new.recording_path<>''",
}
REQUIRED_ROWS = {"recording_health": "id=1", "outbound_circuit": "id=1"}


def schema_problems(conn, *, ready=False):
    """Return missing schema elements for the pre-start or ready contract."""
    problems = []
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    expected = (BASE_TABLES | READY_EXTRA_TABLES) if ready else BASE_TABLES
    for table in sorted(expected - tables):
        problems.append(f"missing table {table}")
    for table, columns in REQUIRED_COLUMNS.items():
        if table not in (BASE_TABLES | READY_EXTRA_TABLES) or table not in tables:
            continue
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for column in columns:
            if column not in have:
                problems.append(f"missing column {table}.{column}")
    index_sql = {r[0]: " ".join(str(r[1] or "").split()).lower()
                 for r in conn.execute(
                     "SELECT name, sql FROM sqlite_master WHERE type='index'")}
    for index in sorted(REQUIRED_INDEXES - set(index_sql)):
        problems.append(f"missing index {index}")
    for index, fragment in sorted(REQUIRED_INDEX_SQL.items()):
        sql = index_sql.get(index)
        if sql is not None and fragment not in sql:
            problems.append(f"index {index} definition differs from the contract")
    trigger_sql = {r[0]: " ".join(str(r[1] or "").split()).lower()
                   for r in conn.execute(
                       "SELECT name, sql FROM sqlite_master WHERE type='trigger'")}
    for trigger in sorted(REQUIRED_TRIGGERS - set(trigger_sql)):
        problems.append(f"missing trigger {trigger}")
    for trigger, fragment in sorted(REQUIRED_TRIGGER_SQL.items()):
        sql = trigger_sql.get(trigger)
        if sql is not None and fragment not in sql:
            problems.append(f"trigger {trigger} definition differs from the contract")
    if ready:
        for table, condition in REQUIRED_ROWS.items():
            if table in tables and conn.execute(
                    f"SELECT 1 FROM {table} WHERE {condition}").fetchone() is None:
                problems.append(f"missing state row {table}")
    return problems


def _check(checks, name, ok, detail):
    checks.append({"name": name, "ok": bool(ok), "detail": detail})
    return ok


def _database_check(path):
    try:
        path = private_database(path)
    except (PermissionError, FileNotFoundError, sqlite3.Error):
        return False, "private state path rejected (symlink, traversal, single link, owner, 0700 parent or 0600 file)"
    if not path.is_file():
        return False, "state database file not found"
    if os.name == "posix":
        info = path.stat()
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
            return False, "state database must be owned and mode 0600"
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        if not row or row[0] != "ok":
            return False, f"integrity_check failed: {row[0] if row else None}"
        problems = schema_problems(conn, ready=False)
    finally:
        conn.close()
    if problems:
        return False, "; ".join(problems[:12])
    return True, "integrity ok, base schema present (17 tables, indexes, trigger)"


def _record_dir_check(path):
    if os.name == "posix":
        from .recording_validation import require_private_directory
        try:
            require_private_directory(path)
        except (PermissionError, ValueError, RuntimeError, OSError) as exc:
            return False, f"record directory rejected: {type(exc).__name__}"
        return True, "private 0700"
    try:
        checked_path(path)
    except PermissionError:
        return False, "record directory path contains symlinks or traversal"
    if not path.is_dir():
        return False, "record directory does not exist"
    if not os.access(path, os.W_OK):
        return False, "record directory is not writable"
    return True, "writable"


def preflight(environ=None, *, state_db, record_dir, min_disk_mb=DEFAULT_MIN_DISK_MB):
    """Run deployment preflight checks and return a JSON-serializable report."""
    if type(min_disk_mb) is not int or min_disk_mb < DEFAULT_MIN_DISK_MB:
        raise ValueError(f"minimum disk requirement is {DEFAULT_MIN_DISK_MB} MiB")
    env = dict(os.environ if environ is None else environ)
    checks = []
    _check(checks, "python_version", sys.version_info >= (3, 12),
           f"{sys.version_info.major}.{sys.version_info.minor}")
    _check(checks, "single_call_limit", env.get("MAX_CONCURRENT_CALLS", "1") == "1",
           "MAX_CONCURRENT_CALLS must remain 1")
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
        except (sqlite3.Error, OSError, ValueError) as exc:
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
    return {
        "ok": all(c["ok"] for c in checks),
        "version": APP_VERSION,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "checks": checks,
    }


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="D04 offline deployment preflight")
    parser.add_argument("--state", required=True, help="path to dialer SQLite database")
    parser.add_argument("--record-dir", required=True, help="private recording directory")
    parser.add_argument("--min-disk-mb", type=int, default=DEFAULT_MIN_DISK_MB)
    args = parser.parse_args(argv)
    if args.min_disk_mb < DEFAULT_MIN_DISK_MB:
        parser.error(f"--min-disk-mb must be at least {DEFAULT_MIN_DISK_MB}")
    report = preflight(state_db=args.state, record_dir=args.record_dir,
                       min_disk_mb=args.min_disk_mb)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
