import os
import sqlite3
from contextlib import closing
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from voice_studio.app import create_app
from voice_studio.operator import bootstrap, verify_password
from voice_studio.storage import StudioDB, MIGRATIONS, configured_paths


@pytest.fixture
def store(tmp_path):
    parent = tmp_path / "studio"
    parent.mkdir(mode=0o700)
    return StudioDB(parent / "state.db",
                    protected=(tmp_path / "middleware.db", tmp_path / "staging.db"))


def test_initialize_repeat_restart_and_pragmas(store):
    store.initialize()
    store.initialize()
    assert not list(store.path.parent.glob("*.backup"))
    restarted = StudioDB(store.path, protected=store.protected)
    with restarted.connection() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM studio_migrations").fetchone()[0] == len(MIGRATIONS)
    if os.name == "posix":
        assert store.path.stat().st_mode & 0o777 == 0o600


def test_forward_migration_preserves_data_and_verified_backup(store):
    store.initialize()
    with store.connection(write=True) as conn:
        conn.execute("INSERT INTO organizations VALUES('org','Demo')")
    next_db = StudioDB(store.path, protected=store.protected,
                       migrations=(*MIGRATIONS, ("CREATE TABLE extra (id INTEGER PRIMARY KEY)",)))
    next_db.initialize()
    next_db.initialize()
    with next_db.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS) + 1
        assert conn.execute("SELECT name FROM organizations").fetchone()[0] == "Demo"
        assert conn.execute("SELECT COUNT(*) FROM extra").fetchone()[0] == 0
    backups = list(store.path.parent.glob("*.backup"))
    assert len(backups) == 1
    with closing(sqlite3.connect(backups[0])) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert conn.execute("SELECT name FROM organizations").fetchone()[0] == "Demo"
    with pytest.raises(RuntimeError):
        with store.connection():
            pass


def test_failed_migration_rolls_back_and_restart_works(store):
    store.initialize()
    failing = StudioDB(store.path, protected=store.protected,
                      migrations=(*MIGRATIONS, ("CREATE TABLE half (id INTEGER)", "INVALID SQL")))
    with pytest.raises(sqlite3.OperationalError):
        failing.initialize()
    with store.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(MIGRATIONS)
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='half'").fetchone() is None
    assert len(list(store.path.parent.glob("*.backup"))) == 1


@pytest.mark.parametrize("tamper", ["checksum", "version", "partial", "unknown"])
def test_modified_schema_fails_closed(store, tamper):
    store.initialize()
    with closing(sqlite3.connect(store.path)) as conn, conn:
        if tamper == "checksum":
            conn.execute("UPDATE studio_migrations SET checksum='bad'")
        elif tamper == "version":
            conn.execute("PRAGMA user_version=999")
        elif tamper == "partial":
            conn.execute("DROP TABLE audit_log")
        else:
            conn.execute("CREATE TABLE unexpected (id INTEGER)")
    with pytest.raises(RuntimeError):
        store.initialize()
    with pytest.raises(RuntimeError):
        with store.connection():
            pass


def test_foreign_db_not_migrated(store):
    with closing(sqlite3.connect(store.path)) as conn, conn:
        conn.execute("CREATE TABLE foreign_data (id INTEGER)")
    if os.name == "posix":
        store.path.chmod(0o600)
    before = store.path.read_bytes()
    with pytest.raises(RuntimeError, match="unknown studio schema"):
        store.initialize()
    assert store.path.read_bytes() == before


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_reject_telephony_path_and_sidecar(store, suffix):
    with pytest.raises(PermissionError):
        StudioDB(str(store.protected[0]) + suffix, protected=store.protected)
    with pytest.raises(PermissionError):
        StudioDB(store.protected[1], protected=store.protected)


def test_hardlink_rejected_before_touching_source(store):
    source = store.protected[0]
    source.write_bytes(b"untouched")
    os.link(source, store.path)
    with pytest.raises(PermissionError):
        StudioDB(store.path, protected=store.protected)
    assert source.read_bytes() == b"untouched"


def test_recheck_protected_paths_before_open(store):
    store.initialize()
    os.link(store.path, store.protected[1])
    with pytest.raises(PermissionError):
        with store.connection():
            pass


def test_environment_requires_explicit_staging_and_absolute_paths(store):
    with pytest.raises(ValueError):
        configured_paths({"STUDIO_DB_PATH": str(store.path)})
    with pytest.raises(ValueError):
        configured_paths({"STUDIO_DB_PATH": "relative.db", "STATE": str(store.protected[1])})
    path, protected = configured_paths({"STUDIO_DB_PATH": str(store.path),
        "DB_PATH": str(store.protected[0]), "STATE": str(store.protected[1])})
    assert path == str(store.path)
    assert set(protected) == {str(p) for p in store.protected}


def test_bootstrap_owner_once(store):
    store.initialize()
    org, user = bootstrap(store, "Test organization", "owner", "synthetic-password")
    with store.connection() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id=?", (user,)).fetchone()
        assert "synthetic-password" not in row[0]
        assert verify_password("synthetic-password", row[0])
        assert not verify_password("wrong-password", row[0])
        assert conn.execute("SELECT role FROM memberships WHERE org_id=?", (org,)).fetchone()[0] == "owner"
        assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 1
    with pytest.raises(RuntimeError):
        bootstrap(store, "Another", "other", "synthetic-password")


def test_standalone_lifespan_no_legacy_import(store):
    store.initialize()
    # Fresh process avoids false positives from the legacy test suite importing
    # middleware before this test's module is collected.
    script = """import sys
from fastapi.testclient import TestClient
from voice_studio.app import create_app
with TestClient(create_app(), base_url='http://localhost') as c:
    assert c.get('/studio/api/v1/health').json() == {'status':'ok','mode':'offline'}
    assert c.post('/api/call/start').status_code == 404
    assert c.post('/api/queue/resume').status_code == 404
    assert c.post('/studio/api/v1/register').status_code == 404
    assert c.get('/studio/api/v1/health', headers={'Host':'evil.example'}).status_code == 400
assert not any(x == 'middleware' or x.startswith('middleware.') for x in sys.modules)
assert 'core.esl_client' not in sys.modules
"""
    env = dict(os.environ, STUDIO_DB_PATH=str(store.path), DB_PATH=str(store.protected[0]),
               STUDIO_STAGING_STATE_PATH=str(store.protected[1]), STATE=str(store.protected[1]))
    subprocess.run([sys.executable, "-c", script], env=env, check=True, timeout=30)


def test_startup_requires_initialized_db(store):
    with pytest.raises(sqlite3.OperationalError):
        with TestClient(create_app(store), base_url="http://localhost"):
            pass
    assert not store.path.exists()
