"""D04: sanitized deployment diagnostics (read-only, no secret values).

Reports versions, presence (boolean) of required secrets, paths, SQLite
integrity and table row counts. Values of secrets, tokens, phone numbers and
transcripts are never included.
"""
import argparse
import json
import os
import platform
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from core.deploy_checks import APP_VERSION, REQUIRED_SECRETS
from scripts.db_backup import table_counts
from core.private_storage import private_database


def default_state_path():
    env = os.getenv("DB_PATH")
    if env:
        return Path(env)
    root = Path(__file__).resolve().parents[1]
    return root / "db" / "dialer.db"


def collect(state_db=None, record_dir=None, environ=None):
    env = dict(os.environ if environ is None else environ)
    state = Path(state_db) if state_db else (Path(env["DB_PATH"]) if env.get("DB_PATH")
                                             else default_state_path())
    report = {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "version": APP_VERSION,
        "python": platform.python_version(),
        "platform": platform.system(),
        "secrets_present": {name: bool(env.get(name)) for name in REQUIRED_SECRETS},
        "esl_host": env.get("ESL_HOST", "127.0.0.1"),
        "state_db": {
            "path": str(state),
            "exists": state.is_file(),
            "bytes": state.stat().st_size if state.is_file() else None,
        },
        "record_dir": {
            "path": record_dir,
            "exists": bool(record_dir) and os.path.isdir(record_dir),
        },
        "integrity": None,
        "tables": None,
    }
    if state.is_file():
        try:
            safe = private_database(state)
            conn = sqlite3.connect(safe.as_uri() + "?mode=ro", uri=True, timeout=30)
            try:
                report["integrity"] = conn.execute("PRAGMA integrity_check").fetchone()[0]
                report["tables"] = table_counts(conn)
            finally:
                conn.close()
        except (sqlite3.Error, OSError, ValueError) as exc:
            report["db_error"] = type(exc).__name__
    report["ok"] = bool(state.is_file()) and report.get("integrity") == "ok" and "db_error" not in report
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="D04 sanitized deployment diagnostics")
    parser.add_argument("--state")
    parser.add_argument("--record-dir")
    args = parser.parse_args(argv)
    report = collect(args.state, args.record_dir)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
