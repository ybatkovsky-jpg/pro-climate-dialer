"""F16b offline failure/restart tests; real SQLite transactions, synthetic data."""
from contextlib import closing
import sqlite3

import pytest
from fastapi.testclient import TestClient

from voice_studio.app import create_app
from voice_studio.storage import StudioDB, MIGRATIONS
from voice_studio.operator import bootstrap
from tests.integration.test_f07_recording import env, signin, P
from tests.integration.test_f16_security import envelope


def test_busy_writer_returns_503_and_recovers(env):
    db,org,_,_,_=env
    body={"org_id":org,"name":"F16 busy recovery"}
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        # A separate SQLite connection is necessary: same-instance lifecycle
        # lock would serialize instead of exercising SQLite's busy timeout.
        with closing(sqlite3.connect(db.path, isolation_level=None)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            try:
                r=c.post(P+"/scenarios",headers=h,json=body)
                envelope(r,503,"storage_unavailable")
            finally:
                lock.rollback()
        with db.connection() as conn:
            assert conn.execute("SELECT count(*) FROM scenarios WHERE name=?",(body["name"],)).fetchone()[0]==0
        assert c.post(P+"/scenarios",headers=h,json=body).status_code==201
        with db.connection() as conn:
            assert conn.execute("SELECT count(*) FROM scenarios WHERE name=?",(body["name"],)).fetchone()[0]==1
            assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]


def test_storage_error_rolls_back_business_transaction(env,monkeypatch,caplog):
    from voice_studio import repositories as repo
    db,org,_,_,_=env
    original=repo.create_scenario
    marker="F16_PRIVATE_STORAGE_ERROR /private/state.db"
    body={"org_id":org,"name":"F16 rollback"}
    def fail_after_insert(*args,**kwargs):
        original(*args,**kwargs)
        raise sqlite3.OperationalError(marker)
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        with monkeypatch.context() as mp:
            mp.setattr(repo,"create_scenario",fail_after_insert)
            r=c.post(P+"/scenarios",headers=h,json=body)
            envelope(r,503,"storage_unavailable")
            assert marker not in r.text and marker not in caplog.text
            with db.connection() as conn:
                assert conn.execute("SELECT count(*) FROM scenarios WHERE name=?",(body["name"],)).fetchone()[0]==0
                assert conn.execute("SELECT count(*) FROM audit_log WHERE request_id=? AND action='scenario_create'",
                    (r.headers["x-request-id"],)).fetchone()[0]==0
        assert c.post(P+"/scenarios",headers=h,json=body).status_code==201


def test_failed_migration_rolls_back_and_restart_preserves_backup(tmp_path):
    root=tmp_path/"migration"
    root.mkdir(mode=0o700)
    path=root/"state.db"
    protected=(tmp_path/"middleware.db",tmp_path/"staging.db")
    old=StudioDB(path,protected=protected,migrations=MIGRATIONS[:-1])
    old.initialize()
    org,owner=bootstrap(old,"F16 recovery","owner","synthetic-password")
    with old.connection() as conn:
        baseline=[tuple(r) for r in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]
    # First execute real schema statements, then fail before migration commit.
    broken=StudioDB(path,protected=protected,migrations=MIGRATIONS[:-1]+(
        MIGRATIONS[-1]+("INVALID F16 SQL",),))
    with pytest.raises(sqlite3.OperationalError):
        broken.initialize()
    with old.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0]==len(MIGRATIONS)-1
        assert [tuple(r) for r in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")]==baseline
        assert conn.execute("SELECT id FROM organizations").fetchone()[0]==org
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='offline_crm_bindings'").fetchone() is None
    backups=list(root.glob(f"state.db.v{len(MIGRATIONS)-1}.*.backup"))
    assert len(backups)==1
    with closing(sqlite3.connect(backups[0])) as backup:
        assert backup.execute("PRAGMA quick_check").fetchone()[0]=="ok"
        assert backup.execute("SELECT id FROM users").fetchone()[0]==owner
    restarted=StudioDB(path,protected=protected)
    restarted.initialize()
    restarted.initialize()
    with restarted.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0]==len(MIGRATIONS)
        assert [tuple(r) for r in conn.execute("SELECT version,checksum FROM studio_migrations ORDER BY version")][:-1]==baseline
        assert conn.execute("SELECT id FROM users").fetchone()[0]==owner
        assert conn.execute("SELECT count(*) FROM offline_crm_bindings").fetchone()[0]==0
        assert conn.execute("PRAGMA foreign_key_check").fetchall()==[]
    assert all(not p.exists() for p in protected)
