"""Fail-closed admission pause for the offline rollback procedure.

The marker is outside SQLite, so restoring an older database cannot reopen
outbound admission. Only a stopped, reviewed deployment may remove it.
No command here restores a live database or stops OS services.
"""
import argparse
import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from core.private_storage import checked_path, private_database, private_fd, private_parent, read_json, write_json


def pause_path(state):
    return Path(str(checked_path(state)) + ".rollback-paused")


def paused(state):
    # A broken symlink or malformed marker is also a pause, not permission.
    return os.path.lexists(pause_path(state))


def assert_admission_open(state):
    if paused(state):
        raise RuntimeError("outbound admission paused for rollback")


def pause(state):
    """Serialize pause with the same BEGIN IMMEDIATE as durable admissions."""
    state = private_database(state)
    marker = pause_path(state)
    with closing(sqlite3.connect(state, timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if not paused(state):
            write_json(marker, {"state": str(state), "epoch": str(uuid4())})
            if os.name == "posix":
                fd = os.open(marker.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        # Malformed markers must never be treated as an ordinary pause
        # that an operator command could automatically clear.
        record = read_json(marker)
        if not isinstance(record, dict) or record.get("state") != str(state) or not record.get("epoch"):
            raise ValueError("invalid rollback pause marker")
    return str(marker)


def database_identity(state):
    path = checked_path(state)
    info = path.lstat()
    return str(path), info.st_dev, info.st_ino


class ReconciliationBusy(RuntimeError):
    pass


@contextmanager
def reconciliation_guard(state):
    """Hold a permanent external guard across the A02 network round trip."""
    path = private_parent(str(checked_path(state)) + ".reconcile-guard", create=True)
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
                raise RuntimeError("unsupported reconciliation lock platform")
        except OSError as exc:
            raise ReconciliationBusy("reconciliation or rollback in progress") from exc
        yield
    finally:
        os.close(fd)


def _require_paused(state):
    marker = pause_path(state)
    if not paused(state):
        raise RuntimeError("rollback admission pause missing")
    record = read_json(marker)
    if not isinstance(record, dict) or record.get("state") != str(checked_path(state)) or not record.get("epoch"):
        raise ValueError("invalid rollback pause marker")


def _check_quiescent(middleware, staging):
    _require_paused(middleware)
    _require_paused(staging)
    with closing(sqlite3.connect(private_database(middleware), timeout=5)) as db:
        if db.execute("SELECT 1 FROM outbound_session LIMIT 1").fetchone():
            raise RuntimeError("middleware outbound session unresolved")
        if db.execute("SELECT 1 FROM outbound_queue_jobs WHERE status='in_progress' LIMIT 1").fetchone():
            raise RuntimeError("middleware queue claim unresolved")
    with closing(sqlite3.connect(private_database(staging), timeout=5)) as db:
        if db.execute("SELECT 1 FROM voice_reservation LIMIT 1").fetchone():
            raise RuntimeError("staging voice reservation unresolved")
        if db.execute("SELECT 1 FROM staging_call_queue WHERE status='claimed' LIMIT 1").fetchone():
            raise RuntimeError("staging queue claim unresolved")


@contextmanager
def rollback_window(middleware, staging):
    """Require both durable gates and hold A02 exclusion during offline restore.

    The caller must independently stop all service processes first. This
    window protects against cooperating admission/reconciliation operations,
    not arbitrary external writes or an unauthorized service manager.
    """
    with reconciliation_guard(middleware):
        _check_quiescent(middleware, staging)
        yield


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("pause", "check"))
    parser.add_argument("--middleware", required=True)
    parser.add_argument("--staging", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "pause":
            # Partial failure leaves the first gate closed, deliberately.
            pause(args.middleware)
            pause(args.staging)
        else:
            with rollback_window(args.middleware, args.staging):
                pass
        result = {"ok": True, "command": args.command}
    except Exception as exc:
        result = {"ok": False, "error": type(exc).__name__, "detail": str(exc)}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
