"""Executable operator command contract on disposable state; no live services."""
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import rollback_guard
from middleware.models import init_db
from scripts import d06_load, db_backup

ROOT = Path(__file__).resolve().parents[2]


def _command(module, *args, env=None, ok=True, parse=True):
    result = subprocess.run([sys.executable, "-m", module, *(str(a) for a in args)],
                            cwd=ROOT, env=env, capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=30)
    assert (result.returncode == 0) is ok, (module, result.returncode, result.stdout, result.stderr)
    return json.loads(result.stdout) if parse else result.stdout


def test_d06_operator_cli_real_offline_roundtrip(tmp_path):
    """Run actual module entrypoints and flags from the runbook."""
    env = dict(os.environ, API_KEY="offline-cli-api-9f1c",
               ESL_PASSWORD="offline-cli-esl-9f1c", YANDEX_API_KEY="offline-cli-yandex-9f1c",
               ESL_HOST="127.0.0.1", MAX_CONCURRENT_CALLS="1", PYTHONUTF8="1")
    state = tmp_path / "middleware.sqlite"
    staging = tmp_path / "staging.sqlite"
    records = tmp_path / "records"
    records.mkdir(mode=0o700)
    init_db(str(state))
    _command("scripts.staging_duplex_call", "--init-state", "--state", staging, env=env, parse=False)
    assert "reserved_session=none" in _command("scripts.staging_duplex_call", "--status", "--state",
                                                staging, env=env, parse=False)
    assert _command("core.deploy_checks", "--state", state, "--record-dir", records,
                    "--min-disk-mb", 256, env=env)["ok"]
    diagnostics = _command("scripts.deploy_diagnostics", "--state", state, "--record-dir", records, env=env)
    assert diagnostics["ok"] and diagnostics["integrity"] == "ok"
    assert not any(env[k] in json.dumps(diagnostics) for k in ("API_KEY", "ESL_PASSWORD", "YANDEX_API_KEY"))
    bad = dict(env, MAX_CONCURRENT_CALLS="2")
    rejected = _command("core.deploy_checks", "--state", state, "--record-dir", records, env=bad, ok=False)
    assert any(c["name"] == "single_call_limit" and not c["ok"] for c in rejected["checks"])

    backup = tmp_path / "middleware-backup.sqlite"
    original = db_backup.sha256_file(state)
    assert _command("scripts.db_backup", "backup", "--state", state, "--out", backup, env=env)["integrity"] == "ok"
    for action in ("verify", "restore-verify"):
        assert _command("scripts.db_backup", action, "--backup", backup, env=env)["ok"]
    assert _command("scripts.db_backup", "backup", "--state", state, "--out", backup,
                    "--overwrite", env=env)["integrity"] == "ok"
    assert not _command("scripts.db_backup", "repair", "--out", backup, env=env)["repaired"]
    assert not _command("scripts.db_backup", "unlock", "--out", backup, env=env)["removed"]
    assert db_backup.sha256_file(state) == original

    # A real child dies in publication, then operator CLI recovers it.
    from tests.integration.test_d04_deploy import _crash_publication
    interrupted = tmp_path / "interrupted.sqlite"
    _crash_publication(state, interrupted, "link-db", False)
    assert not _command("scripts.db_backup", "verify", "--backup", interrupted, env=env, ok=False)["ok"]
    assert _command("scripts.db_backup", "unlock", "--out", interrupted, env=env)["removed"]
    assert _command("scripts.db_backup", "repair", "--out", interrupted, env=env)["repaired"]
    assert _command("scripts.db_backup", "restore-verify", "--backup", interrupted, env=env)["ok"]

    pair = ("--middleware", state, "--staging", staging)
    assert not _command("core.rollback_guard", "check", *pair, env=env, ok=False)["ok"]
    assert _command("core.rollback_guard", "pause", *pair, env=env)["ok"]
    assert _command("core.rollback_guard", "pause", *pair, env=env)["ok"]
    assert _command("core.rollback_guard", "check", *pair, env=env)["ok"]
    assert rollback_guard.paused(state) and rollback_guard.paused(staging)


@pytest.mark.parametrize("module,flags", [
    ("scripts.staging_smoke", ("--state", "--call", "--caller-id", "--gateway", "--tone-dir",
                               "--llm-model", "--tts-model", "--record-dir", "--session-artifact",
                               "--output-report", "--confirm-internal-test", "--confirm-commercial-module",
                               "--confirm-recording", "--crm-portal", "--crm-deal-id", "--confirm-test-crm",
                               "--budget-period", "--tariff-revision", "--reserve-rub", "--esl-port")),
    ("scripts.staging_duplex_call", ("--init-state", "--status", "--state", "--queue-status")),
    ("scripts.staging_smoke_review", ("--state", "--session-artifact", "--report-file", "--output-report",
                                      "--crm-portal", "--crm-deal-id", "--confirm-test-crm", "--crm-comment-id")),
    ("scripts.local_voice_preflight", ("--tone-dir", "--llm-model", "--tts-model")),
    ("scripts.d05_audit", ("--check-ci", "--json")),
    ("scripts.d06_load", ("--sessions", "--overload", "--fault-rounds", "--restart-rounds", "--history", "--out")),
])
def test_d06_operator_cli_help_contract(module, flags):
    output = _command(module, "--help", parse=False)
    assert all(flag in output for flag in flags), (module, output)


def test_d06_load_rejects_dirty_tracked_source(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    git("init")
    source = tmp_path / "source.py"
    source.write_text("value = 1\n", encoding="utf-8")
    git("add", "source.py")
    git("-c", "user.name=Offline", "-c", "user.email=offline@example.invalid", "commit", "-m", "fixture")
    monkeypatch.setattr(d06_load, "ROOT", tmp_path)
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    assert d06_load._exact_head() == git("rev-parse", "HEAD")
    source.write_text("value = 2\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="clean tracked files"):
        d06_load._exact_head()
    git("add", "source.py")
    with pytest.raises(RuntimeError, match="clean tracked files"):
        d06_load._exact_head()


def test_d06_load_rejects_semantically_wrong_success_artifact():
    args = SimpleNamespace(sessions=100, history="stream", overload=8, fault_rounds=1, seed=7)
    report = {"ok": True, "schema": "d06-overload-v1", "admission_limit": 1,
              "requested_contenders": 8, "rejected": 8, "rejected_observed": 8,
              "admitted": 2, "peak_active_slots": 1, "extra_originate": 0,
              "extra_budget_reservations": 0, "extra_crm": 0}
    assert d06_load._validate_report("overload.json", report, args)
    for wrong in ({"rejected": 7}, {"extra_crm": 1}, {"admission_limit": 2}, {"ok": False}):
        assert not d06_load._validate_report("overload.json", {**report, **wrong}, args)
    assert not d06_load._validate_report("endurance-100.json", {"ok": True}, args)
    assert not d06_load._validate_report("a02-restart.json", {"ok": True, "old_slot_released": True}, args)


def test_d06_operator_budget_and_report_review_cli(tmp_path):
    """Actual budget CLI and read-only review from synthetic, terminal evidence."""
    from uuid import uuid4
    from core import voice_accounting
    from core.private_storage import write_json
    from core.voice_budget import VoiceBudget
    from scripts.staging_smoke import report
    env = dict(os.environ, PYTHONUTF8="1", ESL_PASSWORD="offline-cli-secret",
               ESL_HOST="127.0.0.1", STAGING_INTERNAL_PHONE="79000000001",
               CALLER_ID="79000000002", SIP_GATEWAY="offline_gateway", ESL_PORT="8021")
    for key in ("REPORT", "ARTIFACT", "RECONCILED_REPORT", "STAGING_SMOKE_CRM_PORTAL",
                "STAGING_SMOKE_CRM_DEAL_ID"):
        env.pop(key, None)
    state = tmp_path / "staging.sqlite"
    _command("scripts.staging_duplex_call", "--init-state", "--state", state, env=env, parse=False)
    assert _command("scripts.staging_voice_budget", "--state", state, "configure",
                    "--period", "test", "--limit-rub", "1", env=env)["limit_micro"] == 1000000
    tariff = tmp_path / "tariff.json"
    write_json(tariff, {"revision": "v1", "effective_from": 0, "effective_until": 100,
                        "rates": {"telephony": {"unit": "ms", "block": 1000,
                                               "rub_per_block": "0.000001", "round_up_blocks": False}}})
    assert _command("scripts.staging_voice_budget", "--state", state, "register-tariff",
                    "--file", tariff, env=env)["revision"] == "v1"
    uid = str(uuid4())
    budget = VoiceBudget(state)
    with budget._transaction() as db:
        budget.reserve_in_transaction(db, uid, "test", "v1", 100, effective_at=99)
        voice_accounting.terminal(db, uid)
    cdr = tmp_path / "cdr.json"
    write_json(cdr, {"duration_ms": 1000,
                     "meters": [{"meter": "telephony", "unit": "ms", "count": 1000,
                                 "charged_micro": 1, "source_id": "synthetic-cdr"}],
                     "evidence": "offline synthetic evidence"})
    reconciled = _command("scripts.staging_voice_budget", "--state", state, "reconcile",
                          "--session", uid, "--file", cdr, env=env)
    assert reconciled["confirmed_micro"] == 1
    assert _command("scripts.staging_voice_budget", "--state", state, "summary",
                    "--period", "test", env=env)["settled_micro"] == 1
    assert _command("scripts.staging_voice_budget", "--state", state, "inspect",
                    "--session", uid, env=env)["status"] == "confirmed"

    artifact, original, reviewed = (tmp_path / name for name in ("artifact.json", "original.json", "reviewed.json"))
    write_json(artifact, {"session_uuid": uid})
    write_json(original, report(None, None, {}))
    review = _command("scripts.staging_smoke_review", "--state", state, "--session-artifact", artifact,
                      "--report-file", original, "--output-report", reviewed, env=env)
    assert review["cost_per_minute_rub"] == pytest.approx(.00006)
    assert json.loads(reviewed.read_text(encoding="utf-8")) == review
    assert json.loads(original.read_text(encoding="utf-8"))["cost_per_minute_rub"] is None

    # A CLI call without operator approvals must stop before any media/network
    # operation. On Windows the unsupported live-host gate stops even earlier.
    blocked = tmp_path / "blocked.json"
    records = tmp_path / "records"
    records.mkdir(mode=0o700)
    result = _command("scripts.staging_smoke", "--state", state, "--call", "79000000001",
                      "--caller-id", "79000000002", "--gateway", "offline_gateway",
                      "--tone-dir", tmp_path, "--llm-model", "offline", "--tts-model", "offline",
                      "--record-dir", records, "--budget-period", "test", "--tariff-revision", "v1",
                      "--reserve-rub", "0.01", "--output-report", blocked, env=env, ok=False)
    assert len(result) == 9 and result["termination_cause"] == "unconfirmed"
    assert json.loads(blocked.read_text(encoding="utf-8")) == result
    assert _command("scripts.staging_voice_budget", "--state", state, "summary",
                    "--period", "test", env=env)["unresolved"] == 0
