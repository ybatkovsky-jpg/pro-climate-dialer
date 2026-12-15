"""D04: deployment preflight, readiness, diagnostics and SQLite backup/restore.

Only disposable SQLite files and synthetic values are used; no production state,
network or providers are touched.
"""
import json
import os
import sqlite3
from pathlib import Path

import pytest

from core import deploy_checks
from middleware import database
from middleware.models import init_db
from scripts import db_backup, deploy_diagnostics

SECRETS = {
    "ESL_PASSWORD": "offline-esl-9f1c",
    "API_KEY": "offline-api-9f1c",
    "YANDEX_API_KEY": "offline-yandex-9f1c",
}


@pytest.fixture
def deploy_env(tmp_path, monkeypatch):
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("ESL_HOST", "127.0.0.1")
    state = tmp_path / "state.sqlite"
    init_db(str(state))
    records = tmp_path / "records"
    records.mkdir(mode=0o700)
    return state, records


def _seed(state):
    conn = sqlite3.connect(str(state))
    try:
        conn.execute("INSERT INTO calls (call_id, phone) VALUES (?, ?)",
                     ("d04-call-1", "79000000001"))
        conn.commit()
    finally:
        conn.close()


def test_d04_preflight_passes_and_never_echoes_secret_values(deploy_env):
    state, records = deploy_env
    report = deploy_checks.preflight(state_db=str(state), record_dir=str(records))
    assert report["ok"] is True, report
    assert report["version"] == "8.0.0"
    names = {c["name"] for c in report["checks"]}
    assert {"python_version", "secrets", "esl_loopback", "state_db",
            "record_dir", "disk_free"} <= names
    text = json.dumps(report)
    for value in SECRETS.values():
        assert value not in text


@pytest.mark.parametrize("name,value", [
    ("API_KEY", "pro-climate-dialer-api-key-change-me"),
    ("ESL_PASSWORD", "ClueCon"),
    ("YANDEX_API_KEY", ""),
])
def test_d04_preflight_rejects_default_or_empty_secret(deploy_env, monkeypatch, name, value):
    state, records = deploy_env
    monkeypatch.setenv(name, value)
    report = deploy_checks.preflight(state_db=str(state), record_dir=str(records))
    assert report["ok"] is False
    check = next(c for c in report["checks"] if c["name"] == "secrets")
    assert check["ok"] is False and name in check["detail"]
    assert value not in json.dumps(report) or value == ""


def test_d04_preflight_rejects_missing_db_and_non_loopback(deploy_env, monkeypatch, tmp_path):
    state, records = deploy_env
    monkeypatch.setenv("ESL_HOST", "10.0.0.5")
    report = deploy_checks.preflight(state_db=str(tmp_path / "absent.sqlite"),
                                      record_dir=str(records))
    assert report["ok"] is False
    by_name = {c["name"]: c for c in report["checks"]}
    assert by_name["state_db"]["ok"] is False
    assert by_name["esl_loopback"]["ok"] is False


def test_d04_backup_verify_restore_roundtrip(deploy_env, tmp_path):
    state, _ = deploy_env
    _seed(state)
    backup_file = tmp_path / "backup.sqlite"
    manifest = db_backup.backup(str(state), str(backup_file))
    assert manifest["integrity"] == "ok"
    assert manifest["sha256"] == db_backup.sha256_file(backup_file)
    assert manifest["tables"]["calls"] == 1
    assert (tmp_path / "backup.sqlite.json").is_file()
    verified = db_backup.verify(str(backup_file))
    assert verified["ok"] is True, verified
    assert verified["tables"]["calls"] == 1
    restored = db_backup.restore_verify(str(backup_file))
    assert restored["ok"] is True, restored
    assert restored["isolated"] is True and restored["tables"]["calls"] == 1


def test_d04_backup_tamper_detected_and_restore_refused(deploy_env, tmp_path):
    state, _ = deploy_env
    _seed(state)
    backup_file = tmp_path / "backup.sqlite"
    db_backup.backup(str(state), str(backup_file))
    data = bytearray(backup_file.read_bytes())
    data[-1] ^= 0xFF
    backup_file.write_bytes(bytes(data))
    verified = db_backup.verify(str(backup_file))
    assert verified["ok"] is False
    assert any("sha256" in p for p in verified["problems"])
    restored = db_backup.restore_verify(str(backup_file))
    assert restored["ok"] is False


@pytest.mark.asyncio
async def test_d04_readiness_endpoint(api_client, isolated_repos, monkeypatch, tmp_path):
    from middleware.circuit_store import CircuitStore
    CircuitStore(isolated_repos.path).load()  # middleware startup creates runtime state
    response = await api_client.get("/api/ready")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"] == {"database": True, "schema": True}
    assert body["outbound_ready"] is False
    assert body["outbound_blocker"] == "media_route_not_verified"
    health = await api_client.get("/api/health")
    assert health.status_code == 200 and health.json()["version"] == "8.0"
    # A DB initialized but without runtime circuit state is not ready yet.
    pre_start = tmp_path / "pre_start.sqlite"
    init_db(str(pre_start))
    monkeypatch.setattr(database, "DB_PATH", str(pre_start))
    pre = await api_client.get("/api/ready")
    assert pre.status_code == 503
    assert pre.json()["checks"] == {"database": True, "schema": False}
    assert "outbound_circuit" in pre.json()["detail"]["schema"]
    monkeypatch.setattr(database, "DB_PATH", str(tmp_path / "absent.sqlite"))
    not_ready = await api_client.get("/api/ready")
    assert not_ready.status_code == 503
    assert not_ready.json()["status"] == "not_ready"
    assert not_ready.json()["checks"] == {"database": False, "schema": False}


def test_d04_diagnostics_is_sanitized(deploy_env):
    state, records = deploy_env
    _seed(state)
    report = deploy_diagnostics.collect(str(state), str(records))
    assert report["ok"] is True
    assert report["tables"]["calls"] == 1
    assert report["integrity"] == "ok"
    assert report["secrets_present"] == {
        "ESL_PASSWORD": True, "API_KEY": True, "YANDEX_API_KEY": True}
    text = json.dumps(report)
    for value in SECRETS.values():
        assert value not in text
    assert "79000000001" not in text


def test_d04_diagnostics_bad_state_is_not_ok(tmp_path, capsys):
    report = deploy_diagnostics.collect(str(tmp_path / "missing.sqlite"), str(tmp_path))
    assert report["ok"] is False
    code = deploy_diagnostics.main(["--state", str(tmp_path / "missing.sqlite"),
                                    "--record-dir", str(tmp_path)])
    assert code == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_d04_backup_refuses_source_and_existing_target(deploy_env, tmp_path):
    state, _ = deploy_env
    _seed(state)
    with pytest.raises(ValueError):
        db_backup.backup(str(state), str(state))
    target = tmp_path / "backup.sqlite"
    db_backup.backup(str(state), str(target))
    with pytest.raises(FileExistsError):
        db_backup.backup(str(state), str(target))
    again = db_backup.backup(str(state), str(target), overwrite=True)
    assert again["tables"]["calls"] == 1
    assert db_backup.verify(str(target))["ok"] is True


def test_d04_restore_verify_detects_manifest_tamper(deploy_env, tmp_path):
    state, _ = deploy_env
    _seed(state)
    backup_file = tmp_path / "backup.sqlite"
    db_backup.backup(str(state), str(backup_file))
    manifest_file = tmp_path / "backup.sqlite.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    manifest["tables"]["calls"] = 99
    manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
    verified = db_backup.verify(str(backup_file))
    assert verified["ok"] is False and "table counts mismatch" in verified["problems"]
    restored = db_backup.restore_verify(str(backup_file))
    assert restored["ok"] is False


def test_d04_preflight_rejects_db_missing_required_table(deploy_env):
    state, records = deploy_env
    conn = sqlite3.connect(str(state))
    conn.execute("DROP TABLE crm_outbox")
    conn.commit()
    conn.close()
    report = deploy_checks.preflight(state_db=str(state), record_dir=str(records))
    assert report["ok"] is False
    check = next(c for c in report["checks"] if c["name"] == "state_db")
    assert "crm_outbox" in check["detail"]


def test_d04_preflight_rejects_public_db_mode_on_posix(deploy_env):
    if os.name != "posix":
        return
    state, records = deploy_env
    os.chmod(state, 0o644)
    report = deploy_checks.preflight(state_db=str(state), record_dir=str(records))
    assert report["ok"] is False
    check = next(c for c in report["checks"] if c["name"] == "state_db")
    assert "0600" in check["detail"]


def test_d04_backup_manifest_cannot_overlap_source_or_sidecars(tmp_path):
    import hashlib
    # Source DB deliberately named *.json: out=state -> manifest would be source.
    source = tmp_path / "state.json"
    init_db(str(source))
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        db_backup.backup(str(source), str(tmp_path / "state"), overwrite=True)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before
    # Target that is a sidecar of the source.
    with pytest.raises(ValueError):
        db_backup.backup(str(source), str(tmp_path / "state.json-wal"))
    with pytest.raises(ValueError):
        db_backup.backup(str(source), str(tmp_path / "state.json-shm"))
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_d04_backup_refuses_hardlink_to_source(deploy_env, tmp_path):
    state, _ = deploy_env
    link = tmp_path / "alias.sqlite"
    try:
        os.link(state, link)
    except OSError:
        return  # filesystem does not support hard links
    with pytest.raises(ValueError):
        db_backup.backup(str(state), str(link), overwrite=True)


def test_d04_backup_is_atomic_pair_with_lock(deploy_env, tmp_path):
    state, _ = deploy_env
    _seed(state)
    target = tmp_path / "backup.sqlite"
    db_backup.backup(str(state), str(target))
    assert (tmp_path / "backup.sqlite.json").is_file()
    assert not list(tmp_path.glob(".d04-*"))
    # A held lock prevents a concurrent backup from the same target.
    lock = tmp_path / "backup.sqlite.lock"
    lock.write_text("held", encoding="utf-8")
    if os.name == "posix":
        os.chmod(lock, 0o600)
    with pytest.raises(RuntimeError):
        db_backup.backup(str(state), str(target), overwrite=True)
    lock.unlink()


def test_d04_stale_lock_can_be_recovered(deploy_env, tmp_path):
    state, _ = deploy_env
    _seed(state)
    target = tmp_path / "backup.sqlite"
    lock = tmp_path / "backup.sqlite.lock"
    # A real crashed owner, rather than a malformed marker with no PID.
    _crash_lock_owner(target)
    assert lock.exists()
    with pytest.raises(RuntimeError):
        db_backup.backup(str(state), str(target))
    removed = db_backup.unlock(str(target))
    assert removed["removed"] is True
    assert not lock.exists()
    assert db_backup.unlock(str(target))["removed"] is False
    assert db_backup.backup(str(state), str(target))["integrity"] == "ok"


def test_d04_failed_overwrite_keeps_previous_good_pair(deploy_env, tmp_path, monkeypatch):
    state, _ = deploy_env
    _seed(state)
    target = tmp_path / "backup.sqlite"
    first = db_backup.backup(str(state), str(target))
    conn = sqlite3.connect(str(state))
    conn.execute("INSERT INTO calls (call_id, phone) VALUES ('d04-call-2', '79000000002')")
    conn.commit()
    conn.close()
    real_publish = db_backup._publish
    calls = {"n": 0}

    def failing(temp, out, *, overwrite):
        calls["n"] += 1
        if calls["n"] == 2:  # fail while publishing the manifest
            raise OSError("simulated failure publishing manifest")
        return real_publish(temp, out, overwrite=overwrite)

    monkeypatch.setattr(db_backup, "_publish", failing)
    with pytest.raises(OSError):
        db_backup.backup(str(state), str(target), overwrite=True)
    verified = db_backup.verify(str(target))
    assert verified["ok"] is True
    assert verified["sha256"] == first["sha256"]
    assert not (tmp_path / "backup.sqlite.prev").exists()
    assert not (tmp_path / "backup.sqlite.json.prev").exists()


def test_d04_preflight_detects_altered_index_definition(deploy_env):
    state, records = deploy_env
    conn = sqlite3.connect(str(state))
    conn.execute("DROP INDEX idx_calls_phone")
    conn.execute("CREATE INDEX idx_calls_phone ON deals(phone)")
    conn.commit()
    conn.close()
    report = deploy_checks.preflight(state_db=str(state), record_dir=str(records))
    assert report["ok"] is False
    check = next(c for c in report["checks"] if c["name"] == "state_db")
    assert "idx_calls_phone" in check["detail"]


def test_d04_preflight_detects_altered_trigger_definition(deploy_env):
    state, records = deploy_env
    conn = sqlite3.connect(str(state))
    conn.execute("DROP TRIGGER recording_health_after_call")
    conn.execute("CREATE TRIGGER recording_health_after_call AFTER INSERT ON calls "
                 "BEGIN SELECT 1; END")
    conn.commit()
    conn.close()
    report = deploy_checks.preflight(state_db=str(state), record_dir=str(records))
    assert report["ok"] is False
    check = next(c for c in report["checks"] if c["name"] == "state_db")
    assert "recording_health_after_call" in check["detail"]


def test_d04_rollback_is_documented():
    doc = Path(__file__).resolve().parents[2] / "docs" / "D04_DEPLOY.md"
    text = doc.read_text(encoding="utf-8").lower()
    for phrase in ("preflight", "health", "ready", "rollback", "git checkout",
                   "integrity_check", "backup", "restore-verify", "production"):
        assert phrase in text, phrase


def _crash_publication(state, target, point, overwrite):
    """Terminate a real child after a selected rename/publication, bypassing finally."""
    import subprocess
    import sys
    code = """
import os
import sys
from pathlib import Path
from scripts import db_backup as b
state, target, point, overwrite = sys.argv[1:]
original_replace = os.replace
original_publish = b._publish
original_link = os.link

def link(src, dst, *args, **kwargs):
    result = original_link(src, dst, *args, **kwargs)
    if point == 'link-db' and str(dst) == target:
        os._exit(73)
    if point == 'link-manifest' and str(dst) == target + '.json':
        os._exit(73)
    return result

def replace(src, dst, *args, **kwargs):
    result = original_replace(src, dst, *args, **kwargs)
    if point == 'stash-db' and str(dst) == target + '.prev':
        os._exit(73)
    if point == 'stash-manifest' and str(dst) == target + '.json.prev':
        os._exit(73)
    return result

def publish(src, dst, **kwargs):
    original_publish(src, dst, **kwargs)
    if point == 'publish-db' and str(dst) == target:
        os._exit(73)
    if point == 'publish-manifest' and str(dst) == target + '.json':
        os._exit(73)

os.replace = replace
os.link = link
b._publish = publish
b.backup(state, target, overwrite=overwrite == '1')
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(state), str(target), point, str(int(overwrite))],
        cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=30)
    assert result.returncode == 73, result.stderr.decode(errors="replace")


@pytest.mark.parametrize("overwrite,point,expected", [
    (False, "link-db", "new"),
    (False, "link-manifest", "new"),
    (False, "publish-db", "new"),
    (False, "publish-manifest", "new"),
    (True, "stash-db", "previous"),
    (True, "stash-manifest", "previous"),
    (True, "publish-db", "previous"),
    (True, "publish-manifest", "new"),
])
def test_d06_repair_interrupted_publication(deploy_env, tmp_path, overwrite, point, expected):
    state, _ = deploy_env
    _seed(state)
    target = tmp_path / "backup.sqlite"
    previous = db_backup.backup(state, target) if overwrite else None
    if overwrite:
        with sqlite3.connect(state) as conn:
            conn.execute("INSERT INTO calls (call_id, phone) VALUES ('new-call','79000000002')")
    before = db_backup.sha256_file(state)
    _crash_publication(state, target, point, overwrite)
    journal = json.loads(db_backup._journal_path(target).read_text(encoding="utf-8"))
    assert not db_backup.verify(target)["ok"]
    assert not db_backup.restore_verify(target)["ok"]
    # Crash retains the old lock. The existing operator unlock procedure is
    # required; repair never silently removes it.
    with pytest.raises(RuntimeError, match="lock"):
        db_backup.repair(target)
    assert db_backup.unlock(target)["removed"]
    report = db_backup.repair(target)
    assert report == {"ok": True, "repaired": True, "generation": expected}
    verified = db_backup.verify(target)
    assert verified["ok"]
    assert verified["sha256"] == journal["new" if expected == "new" else "old"][0]
    assert verified["tables"]["calls"] == (2 if overwrite and expected == "new" else 1)
    if expected == "previous":
        assert verified["sha256"] == previous["sha256"]
    assert db_backup.restore_verify(target)["ok"]
    assert not db_backup._pending(target)
    assert not list(tmp_path.glob(".d04-*"))
    assert not db_backup._lock_path(target).exists()
    assert db_backup.repair(target)["repaired"] is False
    assert db_backup.sha256_file(state) == before


@pytest.mark.parametrize("artifact", ["db", "manifest", "journal"])
def test_d06_repair_rejects_damaged_artifacts(deploy_env, tmp_path, artifact):
    state, _ = deploy_env
    _seed(state)
    target = tmp_path / "backup.sqlite"
    before = db_backup.sha256_file(state)
    _crash_publication(state, target, "publish-db", False)
    journal_path = db_backup._journal_path(target)
    record = json.loads(journal_path.read_text(encoding="utf-8"))
    damaged = {"db": target, "manifest": tmp_path / record["temps"][1],
               "journal": journal_path}[artifact]
    damaged.write_bytes(b"damaged")
    db_backup.unlock(target)
    files = {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
    with pytest.raises(ValueError):
        db_backup.repair(target)
    assert all(p.read_bytes() == data for p, data in files.items())
    assert db_backup.sha256_file(state) == before
    assert not db_backup.verify(target)["ok"]


def test_d06_repair_refuses_active_lock(deploy_env, tmp_path):
    state, _ = deploy_env
    target = tmp_path / "backup.sqlite"
    db_backup.backup(state, target)
    before = db_backup.sha256_file(state)
    lock = db_backup._acquire_lock(target)
    try:
        lock_bytes = lock.path.read_bytes()
        with pytest.raises(RuntimeError, match="lock"):
            db_backup.repair(target)
        assert lock.path.read_bytes() == lock_bytes
        assert db_backup.verify(target)["ok"]
        assert db_backup.sha256_file(state) == before
    finally:
        lock.release()


@pytest.mark.parametrize("operation", [db_backup.verify, db_backup.restore_verify])
def test_d06_inspection_refuses_replaced_input_after_open(deploy_env, tmp_path, monkeypatch, operation):
    state, _ = deploy_env
    _seed(state)
    target = tmp_path / "backup.sqlite"
    db_backup.backup(state, target)
    replacement = tmp_path / "replacement.sqlite"
    db_backup.backup(state, replacement)
    original_fd = db_backup.private_fd
    held = tmp_path / "held.sqlite"
    changed = False

    def swap(path, flags, **kwargs):
        nonlocal changed
        fd = original_fd(path, flags, **kwargs)
        if Path(path) == target and not changed:
            changed = True
            try:
                os.replace(target, held)
                os.replace(replacement, target)
            except PermissionError:
                # Windows may prohibit renaming an open handle. This is
                # equivalent prevention, not an accepted unsafe inspection.
                os.close(fd)
                raise
        return fd

    before = db_backup.sha256_file(state)
    monkeypatch.setattr(db_backup, "private_fd", swap)
    result = operation(target)
    assert changed
    assert not result["ok"], result
    assert db_backup.sha256_file(state) == before


def test_d06_sha_refuses_symlink_and_hardlink(deploy_env, tmp_path):
    state, _ = deploy_env
    alias = tmp_path / "alias.sqlite"
    try:
        os.link(state, alias)
    except OSError:
        pass
    else:
        try:
            with pytest.raises(PermissionError):
                db_backup.sha256_file(alias)
        finally:
            alias.unlink()
    if os.name == "posix":
        alias.symlink_to(state)
        with pytest.raises(PermissionError):
            db_backup.sha256_file(alias)


def test_d06_publish_does_not_chmod_reopened_path(deploy_env, tmp_path, monkeypatch):
    state, _ = deploy_env
    target = tmp_path / "backup.sqlite"
    db_backup.backup(state, target)
    original = os.chmod
    called = []

    def observe(path, *args, **kwargs):
        if Path(path) in (target, db_backup.manifest_path(target)):
            called.append(path)
            raise AssertionError("publication chmod reopened target")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "chmod", observe)
    assert db_backup.backup(state, target, overwrite=True)["integrity"] == "ok"
    assert not called
    assert db_backup.verify(target)["ok"]


def test_d06_backup_uri_metacharacters_are_literal(tmp_path):
    # '#' is a URI fragment delimiter; '%' can be interpreted as escaping.
    state = tmp_path / "state#%23.sqlite"
    init_db(str(state))
    _seed(state)
    before = db_backup.sha256_file(state)
    target = tmp_path / "backup#%23.sqlite"
    assert db_backup.backup(state, target)["tables"]["calls"] == 1
    assert db_backup.verify(target)["ok"]
    assert db_backup.restore_verify(target)["ok"]
    assert db_backup.sha256_file(state) == before


def test_d06_repair_rejects_candidate_changed_before_copy(deploy_env, tmp_path, monkeypatch):
    state, _ = deploy_env
    _seed(state)
    target = tmp_path / "backup.sqlite"
    _crash_publication(state, target, "publish-db", False)
    db_backup.unlock(target)
    journal = json.loads(db_backup._journal_path(target).read_text(encoding="utf-8"))
    manifest_temp = tmp_path / journal["temps"][1]
    original = db_backup._copy_verified
    before = db_backup.sha256_file(state)
    target_before = target.read_bytes()
    triggered = []

    def swap(source, dest, expected):
        if source == manifest_temp:
            triggered.append(True)
            source.write_bytes(b"changed after candidate selection")
        return original(source, dest, expected)

    monkeypatch.setattr(db_backup, "_copy_verified", swap)
    with pytest.raises(ValueError, match="changed during recovery copy"):
        db_backup.repair(target)
    assert triggered
    assert target.read_bytes() == target_before
    assert not db_backup.manifest_path(target).exists()
    assert db_backup._pending(target)
    assert db_backup.sha256_file(state) == before


def test_d06_repair_rejects_staged_artifact_changed_after_verification(deploy_env, tmp_path, monkeypatch):
    state, _ = deploy_env
    _seed(state)
    target = tmp_path / "backup.sqlite"
    _crash_publication(state, target, "publish-db", False)
    db_backup.unlock(target)
    original = db_backup._verify_candidate
    before = db_backup.sha256_file(state)
    target_before = target.read_bytes()
    triggered = []

    def swap(db, manifest, out):
        original(db, manifest, out)
        if db.name.startswith(".d04-repair-"):
            triggered.append(True)
            manifest.write_bytes(b"changed after verification")

    monkeypatch.setattr(db_backup, "_verify_candidate", swap)
    with pytest.raises(ValueError, match="staged recovery artifact changed"):
        db_backup.repair(target)
    assert triggered
    assert target.read_bytes() == target_before
    assert not db_backup.manifest_path(target).exists()
    assert db_backup._pending(target)
    assert db_backup.sha256_file(state) == before


def test_d06_backup_rejects_source_replaced_before_connect(deploy_env, tmp_path, monkeypatch):
    state, _ = deploy_env
    _seed(state)
    other = tmp_path / "other.sqlite"
    init_db(str(other))
    before = db_backup.sha256_file(state)
    other_before = db_backup.sha256_file(other)
    target = tmp_path / "backup.sqlite"
    held = tmp_path / "held.sqlite"
    connect = sqlite3.connect
    triggered = []

    def swap(database, *args, **kwargs):
        if database == state.as_uri() + "?mode=ro":
            triggered.append(True)
            os.replace(state, held)
            os.replace(other, state)
        return connect(database, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", swap)
    with pytest.raises(PermissionError):
        db_backup.backup(state, target)
    assert triggered
    assert not target.exists()
    assert not db_backup.manifest_path(target).exists()
    if held.exists():
        assert db_backup.sha256_file(held) == before
        assert db_backup.sha256_file(state) == other_before
    else:
        # Windows can refuse replacing a source that is held open.
        assert db_backup.sha256_file(state) == before
        assert db_backup.sha256_file(other) == other_before


def test_d06_backup_includes_committed_wal_with_pinned_source(deploy_env, tmp_path):
    state, _ = deploy_env
    target = tmp_path / "backup.sqlite"
    conn = sqlite3.connect(state)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.execute("INSERT INTO calls (call_id, phone) VALUES ('wal-call','79000000001')")
        conn.commit()
        wal = Path(str(state) + "-wal")
        assert wal.exists() and wal.stat().st_size > 0
        assert db_backup.backup(state, target)["tables"]["calls"] == 1
        assert db_backup.verify(target)["ok"]
    finally:
        conn.close()


def _crash_lock_owner(target):
    import subprocess
    import sys
    code = "import os,sys; from pathlib import Path; from scripts.db_backup import _acquire_lock; lock=_acquire_lock(Path(sys.argv[1])); os._exit(73)"
    result = subprocess.run([sys.executable, "-c", code, str(target)],
                            cwd=Path(__file__).resolve().parents[2],
                            capture_output=True, timeout=30)
    assert result.returncode == 73, result.stderr.decode(errors="replace")


def _lock_child(code, *args):
    import subprocess
    import sys
    return subprocess.Popen(
        [sys.executable, "-c", code, *(str(arg) for arg in args)],
        cwd=Path(__file__).resolve().parents[2],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _await_file(path, child):
    import time
    until = time.monotonic() + 15
    while not path.exists():
        assert child.poll() is None, child.communicate()
        assert time.monotonic() < until, "child did not reach barrier"
        time.sleep(.02)


def test_d06_active_process_lock_cannot_be_unlocked_or_acquired(deploy_env, tmp_path):
    state, _ = deploy_env
    target = tmp_path / "backup.sqlite"
    ready, finish = tmp_path / "owner-ready", tmp_path / "owner-finish"
    code = """
import sys,time
from pathlib import Path
from scripts.db_backup import _acquire_lock
target, ready, finish = map(Path, sys.argv[1:])
lock = _acquire_lock(target)
ready.touch()
until = time.monotonic() + 25
while not finish.exists():
    assert time.monotonic() < until
    time.sleep(.02)
lock.release()
"""
    child = _lock_child(code, target, ready, finish)
    try:
        _await_file(ready, child)
        marker = db_backup._lock_path(target)
        before = marker.read_bytes()
        with pytest.raises(RuntimeError, match="active process"):
            db_backup.unlock(target)
        with pytest.raises(RuntimeError, match="active process"):
            db_backup.backup(state, target)
        with pytest.raises(RuntimeError, match="active process"):
            db_backup.repair(target)
        assert marker.read_bytes() == before
        finish.touch()
        stdout, stderr = child.communicate(timeout=15)
        assert child.returncode == 0, (stdout, stderr)
        assert not marker.exists()
        assert db_backup.backup(state, target)["integrity"] == "ok"
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate(timeout=10)


def test_d06_unlock_serializes_two_processes_and_new_owner(deploy_env, tmp_path):
    state, _ = deploy_env
    target = tmp_path / "backup.sqlite"
    _crash_lock_owner(target)
    gate = tmp_path / "go"
    code = """
import json,sys,time
from pathlib import Path
from scripts.db_backup import unlock
target, gate = map(Path, sys.argv[1:])
until = time.monotonic() + 25
while not gate.exists():
    assert time.monotonic() < until
    time.sleep(.01)
try:
    result = unlock(target)
    print(json.dumps(result))
except RuntimeError as exc:
    assert "active process" in str(exc)
    print(json.dumps({"busy": True}))
"""
    children = [_lock_child(code, target, gate) for _ in range(2)]
    try:
        gate.touch()
        results = []
        for child in children:
            stdout, stderr = child.communicate(timeout=30)
            assert child.returncode == 0, stderr
            results.append(json.loads(stdout))
        assert sum(item.get("removed") is True for item in results) == 1
        assert not db_backup._lock_path(target).exists()
        owner = db_backup._acquire_lock(target)
        try:
            before = owner.path.read_bytes()
            late = _lock_child(code, target, gate)
            try:
                stdout, stderr = late.communicate(timeout=15)
                assert late.returncode == 0, stderr
                assert json.loads(stdout) == {"busy": True}
                assert owner.path.read_bytes() == before
            finally:
                if late.poll() is None:
                    late.kill()
                    late.communicate(timeout=10)
        finally:
            owner.release()
        assert db_backup.backup(state, target)["integrity"] == "ok"
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=10)


def test_d06_owner_does_not_remove_substituted_marker(deploy_env, tmp_path):
    state, _ = deploy_env
    target = tmp_path / "backup.sqlite"
    owner = db_backup._acquire_lock(target)
    moved = tmp_path / "original.lock"
    os.replace(owner.path, moved)
    owner.path.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    if os.name == "posix":
        os.chmod(owner.path, 0o600)
    before = owner.path.read_bytes()
    with pytest.raises(PermissionError, match="path changed"):
        owner.release()
    assert owner.path.read_bytes() == before
    assert moved.exists()
    with pytest.raises(RuntimeError, match="active or unknown"):
        db_backup.unlock(target)


def test_d06_unlock_refuses_marker_replaced_during_pid_check(deploy_env, tmp_path, monkeypatch):
    state, _ = deploy_env
    target = tmp_path / "backup.sqlite"
    _crash_lock_owner(target)
    marker = db_backup._lock_path(target)
    replacement = tmp_path / "replacement.lock"
    replacement.write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    if os.name == "posix":
        os.chmod(replacement, 0o600)
    expected = replacement.read_bytes()
    real = db_backup._pid_alive
    attempted = []

    def swap(pid):
        result = real(pid)
        assert not result
        attempted.append(True)
        os.replace(replacement, marker)
        return result

    monkeypatch.setattr(db_backup, "_pid_alive", swap)
    with pytest.raises(PermissionError):
        db_backup.unlock(target)
    assert attempted
    # POSIX can replace an open marker; Windows may reject the rename.
    if not replacement.exists():
        assert marker.read_bytes() == expected
    else:
        assert replacement.read_bytes() == expected


def _offline_restore_copy(backup, target):
    """Replace only disposable test state, inside rollback_window after stop."""
    import shutil
    assert db_backup.verify(backup)["ok"]
    temp = target.with_name(target.name + ".restore-test")
    with os.fdopen(db_backup.private_fd(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY), "wb") as dst:
        with os.fdopen(db_backup.private_fd(backup, os.O_RDONLY), "rb") as src:
            shutil.copyfileobj(src, dst)
        dst.flush()
        os.fsync(dst.fileno())
    assert db_backup.sha256_file(temp) == db_backup.sha256_file(backup)
    for suffix in db_backup.SIDECARS:
        # All database handles have been closed before the test's offline swap.
        Path(str(target) + suffix).unlink(missing_ok=True)
    os.replace(temp, target)


@pytest.mark.asyncio
async def test_d06_rollback_pause_reconcile_stop_restore_both_stores(
        isolated_repos, api_client, tmp_path, monkeypatch):
    import asyncio
    from uuid import uuid4
    from core import call_handler, rollback_guard
    from core.provider_state_store import ProviderStateStore
    from middleware import auth, outbound_session
    from middleware.database import get_connection
    from middleware.circuit_store import CircuitStore
    from middleware.queue import CallQueue, QueueItem

    middleware = Path(isolated_repos.path)
    staging = tmp_path / "staging.sqlite"
    store = ProviderStateStore(staging)
    store.initialize()
    queue = CallQueue(CircuitStore(str(middleware)))
    queue.restore_circuit()
    monkeypatch.setattr(queue, "_is_calling_hours", lambda: True)
    monkeypatch.setattr(type(queue), "_window", staticmethod(lambda _: True))
    old_middleware = tmp_path / "old-middleware.sqlite"
    old_staging = tmp_path / "old-staging.sqlite"
    db_backup.backup(middleware, old_middleware)
    db_backup.backup(staging, old_staging)
    uid, stage_uid = str(uuid4()), str(uuid4())
    outbound_session.claim(uid)
    outbound_session.transition(uid, "unknown")
    with store.transaction() as st:
        st.active = (stage_uid, "test", "revision")
    rollback_guard.pause(middleware)
    rollback_guard.pause(staging)
    with pytest.raises(RuntimeError, match="paused for rollback"):
        outbound_session.claim(str(uuid4()))
    with pytest.raises(RuntimeError, match="paused for rollback"):
        with store.transaction() as st:
            st.active = (str(uuid4()), "test", "revision")
    with pytest.raises(RuntimeError, match="middleware outbound session unresolved"):
        with rollback_guard.rollback_window(middleware, staging):
            raise AssertionError("restore allowed with unresolved middleware slot")

    monkeypatch.setattr(auth, "API_KEY", "offline-test-key")
    monkeypatch.setattr(call_handler, "_active_handler", None)
    entered, finish = asyncio.Event(), asyncio.Event()
    queries = []

    async def query(session_uuid):
        queries.append(session_uuid)
        entered.set()
        await finish.wait()
        return "false"

    monkeypatch.setattr(outbound_session, "query_channel", query)
    headers = {"X-API-Key": "offline-test-key"}
    task = asyncio.create_task(api_client.post("/api/call/reconcile/" + uid, headers=headers))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        with pytest.raises(rollback_guard.ReconciliationBusy):
            with rollback_guard.rollback_window(middleware, staging):
                raise AssertionError("rollback allowed during A02 query")
        duplicate = await api_client.post("/api/call/reconcile/" + uid, headers=headers)
        assert duplicate.status_code == 409
        assert duplicate.json()["detail"]["basis"] == "reconciliation_or_rollback_in_progress"
        finish.set()
        response = await asyncio.wait_for(task, 5)
    finally:
        finish.set()
        if not task.done():
            await asyncio.wait_for(task, 5)
    assert response.status_code == 200 and queries == [uid]
    assert outbound_session.current() is None
    with get_connection() as db:
        assert db.execute("SELECT COUNT(*) FROM calls WHERE call_id=?", (uid,)).fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM outbound_reconciliation_audit").fetchone()[0] == 1

    # A02 has not released the independent staging slot.
    with pytest.raises(RuntimeError, match="staging voice reservation unresolved"):
        with rollback_guard.rollback_window(middleware, staging):
            raise AssertionError("restore allowed with unresolved staging slot")
    with store.transaction(terminal_confirmed=True) as st:
        assert st.active[0] == stage_uid
        st.active = None
    item = QueueItem(phone="79000000071")
    queue.add(item)
    assert queue.get_next() is None
    assert queue.stats["last_rejection"] == "rollback_admission_paused"
    with get_connection() as db:
        assert db.execute("SELECT status,attempt FROM outbound_queue_jobs WHERE job_id=?",
                          (item.job_id,)).fetchone()[:] == ("pending", 0)

    # The disposable service has no background workers; all API/query and DB
    # operations have finished. Hold exclusion across BOTH actual file swaps.
    with rollback_guard.rollback_window(middleware, staging):
        _offline_restore_copy(old_middleware, middleware)
        _offline_restore_copy(old_staging, staging)
        with pytest.raises(rollback_guard.ReconciliationBusy):
            with rollback_guard.reconciliation_guard(middleware):
                raise AssertionError("A02 allowed inside restore window")
    assert rollback_guard.paused(middleware) and rollback_guard.paused(staging)
    assert db_backup.sha256_file(middleware) == db_backup.sha256_file(old_middleware)
    assert db_backup.sha256_file(staging) == db_backup.sha256_file(old_staging)
    with pytest.raises(RuntimeError, match="paused for rollback"):
        outbound_session.claim(str(uuid4()))
    with pytest.raises(RuntimeError, match="paused for rollback"):
        with ProviderStateStore(staging).transaction() as st:
            st.active = (str(uuid4()), "test", "revision")


@pytest.mark.asyncio
async def test_d06_late_a02_reply_cannot_release_restored_database(
        isolated_repos, api_client, tmp_path, monkeypatch):
    import asyncio
    from uuid import uuid4
    from core import call_handler, rollback_guard
    from middleware import auth, outbound_session
    from middleware.database import get_connection

    state = Path(isolated_repos.path)
    uid = str(uuid4())
    outbound_session.claim(uid)
    outbound_session.transition(uid, "unknown")
    old = tmp_path / "old.sqlite"
    db_backup.backup(state, old)
    rollback_guard.pause(state)
    monkeypatch.setattr(auth, "API_KEY", "offline-test-key")
    monkeypatch.setattr(call_handler, "_active_handler", None)
    entered, finish = asyncio.Event(), asyncio.Event()

    async def query(session_uuid):
        assert session_uuid == uid
        entered.set()
        await finish.wait()
        return "false"

    monkeypatch.setattr(outbound_session, "query_channel", query)
    headers = {"X-API-Key": "offline-test-key"}
    task = asyncio.create_task(api_client.post("/api/call/reconcile/" + uid, headers=headers))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        # Simulate an out-of-protocol operator replacement while A02 awaits
        # its remote response. The restored DB even has the same slot tuple.
        _offline_restore_copy(old, state)
        before = db_backup.sha256_file(state)
        finish.set()
        response = await asyncio.wait_for(task, 5)
    finally:
        finish.set()
        if not task.done():
            await asyncio.wait_for(task, 5)
    assert response.status_code == 409
    assert response.json()["detail"]["basis"] == "database_changed_during_check"
    assert outbound_session.current()["session_uuid"] == uid
    with get_connection() as db:
        assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM outbound_reconciliation_audit").fetchone()[0] == 0
    assert db_backup.sha256_file(state) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["middleware", "staging"])
async def test_d06_pause_serializes_with_inflight_reservation(
        isolated_repos, tmp_path, monkeypatch, kind):
    import asyncio
    import threading
    from uuid import uuid4
    from core import rollback_guard
    from core.provider_state_store import ProviderStateStore
    from middleware import outbound_session

    state = Path(isolated_repos.path) if kind == "middleware" else tmp_path / "staging.sqlite"
    uid = str(uuid4())
    if kind == "staging":
        store = ProviderStateStore(state)
        store.initialize()
    entered, release = threading.Event(), threading.Event()
    pause_started = threading.Event()
    real = rollback_guard.assert_admission_open

    def check(path):
        real(path)
        entered.set()
        assert release.wait(5), "reservation barrier timed out"

    if kind == "middleware":
        monkeypatch.setattr(outbound_session, "assert_admission_open", check)
        def reserve():
            outbound_session.claim(uid)
    else:
        monkeypatch.setattr(rollback_guard, "assert_admission_open", check)
        def reserve():
            with store.transaction() as st:
                st.active = (uid, "test", "revision")

    def pause():
        pause_started.set()
        rollback_guard.pause(state)

    admission = asyncio.create_task(asyncio.to_thread(reserve))
    pausing = None
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        pausing = asyncio.create_task(asyncio.to_thread(pause))
        assert await asyncio.to_thread(pause_started.wait, 3)
        assert not rollback_guard.paused(state)
        assert not pausing.done()
        release.set()
        await asyncio.wait_for(admission, 5)
        await asyncio.wait_for(pausing, 5)
    finally:
        release.set()
        await asyncio.gather(admission, *([pausing] if pausing is not None else []),
                             return_exceptions=True)
    assert rollback_guard.paused(state)
    if kind == "middleware":
        assert outbound_session.current()["session_uuid"] == uid
        with pytest.raises(RuntimeError, match="paused for rollback"):
            outbound_session.claim(str(uuid4()))
    else:
        with store.transaction() as st:
            assert st.active[0] == uid
        with pytest.raises(RuntimeError, match="paused for rollback"):
            with store.transaction() as st:
                st.active = (str(uuid4()), "test", "revision")


def test_d06_repair_rejects_third_link_after_interrupted_publication(deploy_env, tmp_path):
    state, _ = deploy_env
    _seed(state)
    target = tmp_path / "backup.sqlite"
    _crash_publication(state, target, "link-db", False)
    db_backup.unlock(target)
    extra = tmp_path / "unrelated-link.sqlite"
    os.link(target, extra)
    before = target.read_bytes()
    with pytest.raises(PermissionError, match="unexpected publication links"):
        db_backup.repair(target)
    assert target.read_bytes() == extra.read_bytes() == before
    assert target.stat().st_nlink == 3
    assert db_backup._pending(target)
    extra.unlink()
    assert db_backup.repair(target)["ok"]
    assert db_backup.verify(target)["ok"]


def test_d06_cleanup_failure_keeps_repair_journal(deploy_env, tmp_path, monkeypatch):
    state, _ = deploy_env
    target = tmp_path / "backup.sqlite"
    db_backup.backup(state, target)
    _seed(state)
    before = db_backup.sha256_file(state)
    previous = Path(str(target) + ".prev")
    original = Path.unlink

    def fail(path, *args, **kwargs):
        if path == previous:
            raise PermissionError("injected cleanup failure")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "unlink", fail)
        with pytest.raises(PermissionError, match="cleanup failure"):
            db_backup.backup(state, target, overwrite=True)
    assert db_backup._journal_path(target).exists()
    assert previous.exists()
    assert not db_backup.verify(target)["ok"]
    assert db_backup.repair(target) == {"ok": True, "repaired": True, "generation": "new"}
    assert db_backup.verify(target)["tables"]["calls"] == 1
    assert not db_backup._pending(target)
    assert db_backup.sha256_file(state) == before


@pytest.mark.parametrize("operation", [db_backup.verify, db_backup.restore_verify])
def test_d06_inspection_refuses_manifest_replaced_after_read(deploy_env, tmp_path, monkeypatch, operation):
    state, _ = deploy_env
    _seed(state)
    target = tmp_path / "backup.sqlite"
    db_backup.backup(state, target)
    manifest = db_backup.manifest_path(target)
    replacement = tmp_path / "replacement.json"
    replacement.write_bytes(b'{"tampered": true}')
    if os.name == "posix":
        os.chmod(replacement, 0o600)
    original = db_backup._load_manifest
    triggered = []

    def swap(path):
        result = original(path)
        os.replace(replacement, manifest)
        triggered.append(True)
        return result

    monkeypatch.setattr(db_backup, "_load_manifest", swap)
    result = operation(target)
    assert triggered
    assert not result["ok"]
    assert "manifest changed during inspection" in result["problems"]
    assert manifest.read_bytes() == b'{"tampered": true}'


@pytest.mark.asyncio
async def test_d06_a02_rejects_replacement_at_apply_connection(isolated_repos, tmp_path, monkeypatch):
    """The replacement occurs AFTER the pre-apply check, before opening SQLite."""
    from contextlib import contextmanager
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from middleware import outbound_session
    from middleware.database import get_connection

    state = Path(isolated_repos.path)
    uid = str(uuid4())
    outbound_session.claim(uid)
    outbound_session.transition(uid, "unknown")
    old = tmp_path / "old.sqlite"
    db_backup.backup(state, old)
    count = 0

    @contextmanager
    def connect(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 2:
            _offline_restore_copy(old, state)
        with get_connection(*args, **kwargs) as conn:
            yield conn

    monkeypatch.setattr(outbound_session, "get_connection", connect)
    monkeypatch.setattr(outbound_session, "query_channel", AsyncMock(return_value="false"))
    result = await outbound_session.reconcile(uid)
    assert count == 2
    assert result["decision"] == "conflict"
    assert result["basis"] == "database_changed_during_check"
    with get_connection() as db:
        assert db.execute("SELECT session_uuid FROM outbound_session").fetchone()[0] == uid
        assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM outbound_reconciliation_audit").fetchone()[0] == 0


def test_d06_pause_lookup_error_is_not_open(deploy_env, monkeypatch):
    from core import rollback_guard
    state, _ = deploy_env
    marker = rollback_guard.pause_path(state)
    original = Path.lstat

    def inaccessible(path, *args, **kwargs):
        if path == marker:
            raise PermissionError("injected marker lookup failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", inaccessible)
    with pytest.raises(PermissionError):
        rollback_guard.assert_admission_open(state)


def test_d06_pause_requires_canonical_epoch_and_distinct_databases(deploy_env):
    from core import rollback_guard
    from core.private_storage import write_json
    state, _ = deploy_env
    marker = rollback_guard.pause_path(state)
    write_json(marker, {"state": str(state), "epoch": "not-a-uuid"})
    assert rollback_guard.paused(state)
    with pytest.raises(ValueError, match="invalid rollback pause marker"):
        rollback_guard.pause(state)
    with pytest.raises(ValueError, match="distinct"):
        with rollback_guard.rollback_window(state, state):
            raise AssertionError("same file allowed as two stores")


def test_d06_reconciliation_guard_checks_owned_inode(deploy_env, tmp_path):
    from core import rollback_guard
    state, _ = deploy_env
    path = Path(str(state) + ".reconcile-guard")
    moved = tmp_path / "moved.guard"
    with rollback_guard.reconciliation_guard(state) as owned:
        owned()
        try:
            os.replace(path, moved)
        except PermissionError:
            # Windows can refuse renaming a held handle; still verify ownership.
            owned()
        else:
            with os.fdopen(db_backup.private_fd(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY), "wb"):
                pass
            with pytest.raises(rollback_guard.ReconciliationBusy):
                owned()
    # Do not silently use arbitrary data as a kernel guard.
    path.write_bytes(b"not an empty lock file")
    with pytest.raises(PermissionError, match="empty lock file"):
        with rollback_guard.reconciliation_guard(state):
            raise AssertionError("nonempty guard accepted")


def test_d06_private_fifo_or_directory_rejected_without_hang(deploy_env, tmp_path):
    import subprocess
    import sys
    from core import rollback_guard
    state, _ = deploy_env
    marker = rollback_guard.pause_path(state)
    if os.name == "posix":
        os.mkfifo(marker, 0o600)
    else:
        marker.mkdir()
    assert rollback_guard.paused(state)
    result = subprocess.run(
        [sys.executable, "-c",
         "import sys; from core.rollback_guard import pause; pause(sys.argv[1])",
         str(state)], cwd=Path(__file__).resolve().parents[2],
        capture_output=True, timeout=10)
    assert result.returncode != 0
    assert b"PermissionError" in result.stderr or b"IsADirectoryError" in result.stderr
    assert marker.exists()


def test_d06_preflight_diagnostics_use_literal_uri_and_reject_hardlink(deploy_env, tmp_path):
    state, records = deploy_env
    literal = tmp_path / "state#%23.sqlite"
    init_db(str(literal))
    assert deploy_checks.preflight(state_db=literal, record_dir=records)["ok"]
    report = deploy_diagnostics.collect(literal, str(records))
    assert report["ok"] and "calls" in report["tables"]
    alias = tmp_path / "hardlink.sqlite"
    os.link(state, alias)
    try:
        assert not deploy_checks.preflight(state_db=alias, record_dir=records)["ok"]
        assert not deploy_diagnostics.collect(alias, str(records))["ok"]
    finally:
        alias.unlink()
    assert deploy_checks.preflight(state_db=state, record_dir=records)["ok"]


def test_d06_preflight_disk_floor_cannot_be_lowered(deploy_env):
    state, records = deploy_env
    with pytest.raises(ValueError, match="minimum disk requirement"):
        deploy_checks.preflight(state_db=state, record_dir=records, min_disk_mb=0)


@pytest.mark.parametrize("point", ["scratch-copy", "restore-db"])
def test_d06_repair_itself_can_crash_and_retry(deploy_env, tmp_path, point):
    import subprocess
    import sys
    state, _ = deploy_env
    target = tmp_path / "backup.sqlite"
    old = db_backup.backup(state, target)
    _seed(state)
    before = db_backup.sha256_file(state)
    _crash_publication(state, target, "publish-db", True)
    db_backup.unlock(target)
    code = """
import os, sys
from scripts import db_backup as b
target, point = sys.argv[1:]
original_copy = b._copy_verified
original_replace = os.replace
def copy(src, dst, digest):
    if point == "scratch-copy":
        dst.write_bytes(b"partial scratch")
        os._exit(73)
    return original_copy(src, dst, digest)
def replace(src, dst, *args, **kwargs):
    result = original_replace(src, dst, *args, **kwargs)
    if point == "restore-db" and str(dst) == target:
        os._exit(73)
    return result
b._copy_verified = copy
os.replace = replace
b.repair(target)
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(target), point],
        cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=30)
    assert result.returncode == 73, result.stderr.decode(errors="replace")
    assert list(tmp_path.glob(".d04-repair-*"))
    assert not db_backup.verify(target)["ok"]
    assert db_backup.unlock(target)["removed"]
    assert db_backup.repair(target)["ok"]
    assert db_backup.verify(target)["sha256"] == old["sha256"]
    assert not list(tmp_path.glob(".d04-*"))
    assert db_backup.sha256_file(state) == before


@pytest.mark.parametrize("phase", ["lock", "pending"])
def test_d06_interrupted_json_serialization_does_not_publish_partial_marker(deploy_env, tmp_path, phase):
    import subprocess
    import sys
    state, _ = deploy_env
    target = tmp_path / "backup.sqlite"
    old = db_backup.backup(state, target)
    _seed(state)
    before = db_backup.sha256_file(state)
    code = """
import os,sys,json
from scripts import db_backup as b
state, target, phase = sys.argv[1:]
original = json.dump
def dump(value, handle, *args, **kwargs):
    if ((phase == "lock" and isinstance(value, dict) and "pid" in value) or
        (phase == "pending" and isinstance(value, dict) and "temps" in value)):
        handle.write('{"partial":')
        handle.flush()
        os.fsync(handle.fileno())
        os._exit(73)
    return original(value, handle, *args, **kwargs)
json.dump = dump
b.backup(state,target,overwrite=True)
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(state), str(target), phase],
        cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=30)
    assert result.returncode == 73, result.stderr.decode(errors="replace")
    assert not db_backup._pending(target)
    assert db_backup.verify(target)["sha256"] == old["sha256"]
    assert db_backup.unlock(target)["removed"] is (phase == "pending")
    assert db_backup.backup(state, target, overwrite=True)["tables"]["calls"] == 1
    assert db_backup.verify(target)["ok"]
    assert db_backup.sha256_file(state) == before
