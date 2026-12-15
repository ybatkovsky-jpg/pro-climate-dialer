"""C04: real disposable SQLite, deterministic clock, no live calls or CRM."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytz

from middleware import api, auth, contact_consent, outbound_session
from middleware import queue as qmod
from middleware.circuit_store import CircuitStore
from middleware.database import get_connection
from middleware.models import CallRecord, Deal, init_db
from middleware.queue import CallQueue, QueueItem, QueueItemStatus, QueueRejected

PHONE = "79000000071"
ALIAS = "89000000071"
OTHER = "79000000072"


def utc(day=14, hour=0, minute=0, second=0):
    return datetime(2026, 12, day, hour, minute, second, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(value=utc(hour=2))  # 12:00 Vladivostok.
    monkeypatch.setattr(qmod, "time", SimpleNamespace(time=lambda: now.value))
    monkeypatch.setattr(qmod, "CALLING_TZ", "Asia/Vladivostok")
    monkeypatch.setattr(qmod, "CALLING_HOURS_START", 9)
    monkeypatch.setattr(qmod, "CALLING_HOURS_END", 20)
    monkeypatch.setattr(qmod, "CALL_INTERVAL_S", 30)
    monkeypatch.setattr(qmod, "MAX_RETRY_ATTEMPTS", 3)
    return now


def reopen(repos):
    queue = CallQueue(CircuitStore(repos.path))
    queue.restore_circuit()
    queue.load_from_db()
    return queue


def job(uid):
    with get_connection() as db:
        row = db.execute("SELECT * FROM outbound_queue_jobs WHERE job_id=?", (uid,)).fetchone()
        return dict(row)


@pytest.mark.parametrize("start,end,hour,minute,second,expected", [
    (9, 20, 8, 59, 59, False),
    (9, 20, 9, 0, 0, True),
    (9, 20, 19, 59, 59, True),
    (9, 20, 20, 0, 0, False),
    (22, 6, 21, 59, 59, False),
    (22, 6, 22, 0, 0, True),
    (22, 6, 0, 0, 0, True),
    (22, 6, 5, 59, 59, True),
    (22, 6, 6, 0, 0, False),
])
def test_window_boundaries(clock, monkeypatch, start, end, hour, minute, second, expected):
    monkeypatch.setattr(qmod, "CALLING_HOURS_START", start)
    monkeypatch.setattr(qmod, "CALLING_HOURS_END", end)
    local = pytz.timezone("Asia/Vladivostok").localize(datetime(2026, 12, 14, hour, minute, second))
    clock.value = local.timestamp()
    assert CallQueue()._is_calling_hours() is expected
    if expected:
        assert CallQueue.next_window(clock.value) == clock.value
    else:
        next_at = CallQueue.next_window(clock.value)
        assert next_at > clock.value
        assert CallQueue._window(next_at)
        assert not CallQueue._window(next_at - 1)


def test_explicit_timezone_and_invalid_configuration(clock, monkeypatch):
    assert CallQueue()._is_calling_hours()  # 02:00 UTC is 12:00 Vladivostok.
    monkeypatch.setattr(qmod, "CALLING_TZ", "UTC")
    assert not CallQueue()._is_calling_hours()
    assert CallQueue.next_window(clock.value) == utc(hour=9)
    monkeypatch.setattr(qmod, "CALLING_TZ", "Invalid/Zone")
    with pytest.raises(QueueRejected, match="invalid_calling_timezone"):
        CallQueue()._is_calling_hours()
    monkeypatch.setattr(qmod, "CALLING_TZ", "UTC")
    monkeypatch.setattr(qmod, "CALLING_HOURS_END", 9)
    with pytest.raises(QueueRejected, match="invalid_calling_window"):
        CallQueue()._is_calling_hours()


def test_outside_window_persists_next_opening_after_restart(isolated_repos, clock, monkeypatch):
    monkeypatch.setattr(qmod, "CALLING_HOURS_START", 22)
    monkeypatch.setattr(qmod, "CALLING_HOURS_END", 6)
    clock.value = utc(hour=0)  # 10:00 local, next opening is 12:00 UTC.
    queue = reopen(isolated_repos)
    item = QueueItem(phone=PHONE)
    queue.add(item)
    assert job(item.job_id)["status"] == "scheduled"
    assert job(item.job_id)["next_allowed_at"] == utc(hour=12)
    restarted = reopen(isolated_repos)
    assert restarted.get_next() is None
    assert restarted.stats["next_allowed_at"] == utc(hour=12)
    clock.value = utc(hour=11, minute=59, second=59)
    assert restarted.get_next() is None
    clock.value += 1
    picked = restarted.get_next()
    assert picked.job_id == item.job_id and picked.attempt == 1
    assert job(item.job_id)["status"] == "in_progress"


def test_restart_restores_pending_scheduled_and_terminal_not_deals(isolated_repos, clock):
    queue = reopen(isolated_repos)
    historical_deal = isolated_repos.deals.create(Deal(phone="79000000073"))
    first = QueueItem(phone=PHONE)
    queue.add(first)
    assert queue.get_next().job_id == first.job_id
    queue.mark_completed(PHONE, "refusal")
    pending = QueueItem(phone=OTHER, priority=4)
    queue.add(pending)
    scheduled = queue.schedule_callback("79000000074", clock.value + 3600)
    restarted = reopen(isolated_repos)
    assert restarted.size == 2
    assert restarted.stats["completed"] == 1
    assert restarted.stats["pending"] == 1 and restarted.stats["scheduled"] == 1
    assert job(first.job_id)["status"] == "completed"
    assert job(scheduled.job_id)["next_allowed_at"] == clock.value + 3600
    assert restarted.get_next() is None  # Persisted interval, not reset on restart.
    assert restarted.stats["last_rejection"] == "call_interval_not_elapsed"
    clock.value += 30
    assert restarted.get_next().job_id == pending.job_id
    restarted.mark_completed(OTHER, "refusal")
    clock.value += 30
    assert restarted.get_next() is None
    assert isolated_repos.deals.get_by_id(historical_deal) is not None
    assert restarted.size == 1


def test_attempt_limit_survives_restart_and_normalized_alias(isolated_repos, clock, monkeypatch):
    monkeypatch.setattr(qmod, "MAX_RETRY_ATTEMPTS", 2)
    queue = reopen(isolated_repos)
    one = QueueItem(phone=PHONE)
    queue.add(one)
    assert queue.get_next().attempt == 1
    queue.mark_failed(PHONE, "transport_lost", retry=True)
    assert queue.size == 0 and job(one.job_id)["status"] == "failed"
    assert job(one.job_id)["reason"] == "transport_lost"
    clock.value += 30
    queue = reopen(isolated_repos)
    with pytest.raises(QueueRejected, match="explicit_retry_confirmation_required"):
        queue.add(QueueItem(phone=ALIAS))
    two = QueueItem(phone=ALIAS)
    queue.add(two, confirm_retry=True)
    assert queue.get_next().attempt == 2
    queue.mark_failed(ALIAS, "recording_failed", retry=True)
    clock.value += 30
    queue = reopen(isolated_repos)
    assert queue.size == 0 and queue.get_next() is None
    with pytest.raises(QueueRejected, match="phone_attempt_limit_reached"):
        queue.add(QueueItem(phone=PHONE), confirm_retry=True)
    assert queue.stats["last_rejection"] == "phone_attempt_limit_reached"
    with get_connection() as db:
        assert tuple(db.execute("SELECT phone_key,attempts FROM outbound_phone_attempts").fetchone()) == ("+79000000071", 2)
        assert db.execute("SELECT count(*) FROM outbound_queue_jobs").fetchone()[0] == 2


def test_duplicate_normalized_phone_and_concurrent_claim(isolated_repos, clock):
    queue = reopen(isolated_repos)
    first = QueueItem(phone=PHONE)
    queue.add(first)
    with pytest.raises(QueueRejected, match="phone_already_queued"):
        queue.add(QueueItem(phone=ALIAS), confirm_retry=True)
    queue.add(QueueItem(phone=OTHER))
    assert queue.get_next().job_id == first.job_id
    assert queue.get_next() is None
    assert queue.stats["last_rejection"] == "concurrent_call_limit_reached"


def test_interrupted_job_not_retried_and_slot_survives_restart(isolated_repos, clock):
    queue = reopen(isolated_repos)
    first = QueueItem(phone=PHONE)
    queue.add(first)
    uid = str(uuid4())
    queue.admit_start(first, uid)
    outbound_session.claim(uid, phone=PHONE, scenario=first.scenario)
    other = QueueItem(phone=OTHER)
    queue.add(other)
    restarted = reopen(isolated_repos)
    assert job(first.job_id)["status"] == "interrupted"
    assert job(first.job_id)["reason"] == "restart_during_call"
    assert job(first.job_id)["session_uuid"] == uid
    assert outbound_session.current()["session_uuid"] == uid
    clock.value += 30
    assert restarted.get_next() is None
    assert restarted.stats["last_rejection"] == "unresolved_outbound_session"
    assert job(other.job_id)["status"] == "pending"
    assert restarted.size == 1
    with pytest.raises(QueueRejected, match="explicit_retry_confirmation_required"):
        restarted.add(QueueItem(phone=PHONE))


def test_opt_out_cancels_pending_and_blocks_explicit_retry(isolated_repos, clock):
    queue = reopen(isolated_repos)
    item = queue.schedule_callback(PHONE, clock.value + 60)
    uid = str(uuid4())
    outbound_session.claim(uid, phone=ALIAS, scenario="cold_call")
    contact_consent.suppress(uid)
    restarted = reopen(isolated_repos)
    assert restarted.size == 0
    assert job(item.job_id)["status"] == "cancelled"
    assert job(item.job_id)["reason"] == "contact_suppressed"
    with pytest.raises(contact_consent.ContactSuppressed, match="contact suppressed"):
        restarted.add(QueueItem(phone=PHONE), confirm_retry=True)
    with pytest.raises(contact_consent.ContactSuppressed, match="contact suppressed"):
        restarted.schedule_callback(ALIAS, clock.value, confirm_retry=True)
    with pytest.raises(contact_consent.ContactSuppressed, match="contact suppressed"):
        restarted.admit_start(QueueItem(phone=PHONE), str(uuid4()), confirm_retry=True)


def test_preclaimed_job_deferred_without_consuming_attempt(isolated_repos, clock):
    queue = reopen(isolated_repos)
    item = QueueItem(phone=PHONE)
    queue.add(item)
    assert queue.get_next().attempt == 1
    clock.value = utc(hour=10)  # 20:00 local, exactly closing.
    with pytest.raises(QueueRejected, match="outside_calling_hours"):
        queue.admit_start(item, str(uuid4()))
    row = job(item.job_id)
    assert row["status"] == "scheduled" and row["attempt"] == 0
    assert row["next_allowed_at"] == utc(day=14, hour=23)
    assert row["session_uuid"] is None
    assert outbound_session.current() is None
    with get_connection() as db:
        assert db.execute("SELECT attempts FROM outbound_phone_attempts").fetchone()[0] == 0


@pytest.mark.asyncio
async def test_api_start_outside_window_never_originates(isolated_repos, clock, monkeypatch, api_client):
    from core import call_handler
    from core.esl_client import esl_client
    queue = reopen(isolated_repos)
    monkeypatch.setattr(api, "call_queue", queue)
    monkeypatch.setattr(api, "require_verified_media_route", lambda: None)
    monkeypatch.setattr(auth, "API_KEY", "offline-test-key")
    monkeypatch.setattr(call_handler, "_active_handler", None)
    originate = AsyncMock()
    monkeypatch.setattr(esl_client, "originate", originate)
    clock.value = utc(hour=10)
    r = await api_client.post("/api/call/start", headers={"X-API-Key": "offline-test-key"}, json={"phone": PHONE})
    assert r.status_code == 409 and r.json()["detail"] == "outside_calling_hours"
    originate.assert_not_awaited()
    assert outbound_session.current() is None
    assert queue.stats["scheduled"] == 1
    with get_connection() as db:
        assert tuple(db.execute("SELECT status,attempt,session_uuid FROM outbound_queue_jobs").fetchone()) == ("scheduled", 0, None)


@pytest.mark.asyncio
async def test_crm_recording_and_circuit_alerts_are_independent(isolated_repos, clock, monkeypatch, api_client):
    queue = reopen(isolated_repos)
    deal_id = isolated_repos.deals.create(Deal(phone=PHONE, bitrix_deal_id="42"))
    uid = str(uuid4())
    isolated_repos.calls.create(CallRecord(call_id=uid, phone=PHONE, deal_id=deal_id))
    with get_connection() as db, db:
        db.execute("""INSERT INTO crm_outbox(session_uuid,operation,local_deal_id,bitrix_deal_id,portal,
            phone,payload,state,reason,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (uid,"comment",deal_id,"42","test.bitrix24.ru",PHONE,"{}","unknown","provider_timeout",clock.value))
        db.execute("""INSERT INTO crm_recordings(session_uuid,storage_id,portal,local_deal_id,bitrix_deal_id,
            phone,name,size,sha256,phase,status,reason,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (uid,"1","test.bitrix24.ru",deal_id,"42",PHONE,"record.wav",1,"a"*64,"upload","pending","authentication",clock.value))
    for _ in range(3):
        queue.record_recording_failure()
    assert queue.stats["recording_alert"] and not queue.paused
    assert queue.stats["consecutive_technical_failures"] == 0
    for _ in range(3):
        queue.record_technical_failure()
    restarted = reopen(isolated_repos)
    assert restarted.paused and restarted.stats["recording_failures"] == 3
    assert restarted.stats["consecutive_technical_failures"] == 3
    assert restarted.stats["crm"] == {"pending": 1, "unknown": 1, "failures": 2,
        "reasons": {"provider_timeout": 1, "authentication": 1}, "alert": True, "storage_error": False}
    monkeypatch.setattr(api, "call_queue", restarted)
    monkeypatch.setattr(auth, "API_KEY", "offline-test-key")
    for route in ("/api/queue", "/api/stats"):
        r = await api_client.get(route, headers={"X-API-Key": "offline-test-key"})
        assert r.status_code == 200
        stats = r.json() if route == "/api/queue" else r.json()["queue"]
        assert stats["crm"]["failures"] == 2
        assert stats["recording_failures"] == stats["consecutive_technical_failures"] == 3
    with get_connection() as db, db:
        db.execute("UPDATE crm_outbox SET state='confirmed',reason='' WHERE session_uuid=?", (uid,))
        db.execute("UPDATE crm_recordings SET status='confirmed',reason='' WHERE session_uuid=?", (uid,))
    assert not restarted.stats["crm"]["alert"]
    assert restarted.stats["recording_alert"] and restarted.paused


def test_idempotent_migration_preserves_calls_deals_and_slot(isolated_repos, clock):
    deal_id = isolated_repos.deals.create(Deal(phone=PHONE))
    uid = str(uuid4())
    isolated_repos.calls.create(CallRecord(call_id=uid, phone=PHONE, deal_id=deal_id, status="completed"))
    active = str(uuid4())
    outbound_session.claim(active, phone=OTHER, scenario="cold_call")
    with get_connection() as db, db:
        for table in ("outbound_queue_jobs", "outbound_phone_attempts", "outbound_queue_runtime"):
            db.execute(f"DROP TABLE {table}")
    init_db(isolated_repos.path)
    init_db(isolated_repos.path)
    restarted = reopen(isolated_repos)
    assert restarted.size == 0  # No implicit jobs from existing deals/calls.
    assert isolated_repos.calls.get_by_call_id(uid).status == "completed"
    assert isolated_repos.deals.get_by_id(deal_id).phone == PHONE
    assert outbound_session.current()["session_uuid"] == active
    with get_connection() as db:
        assert db.execute("SELECT count(*) FROM outbound_queue_runtime").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM outbound_phone_attempts").fetchone()[0] == 0


def test_d06_preclaimed_job_cannot_bind_after_rollback_pause(isolated_repos, clock):
    from core.rollback_guard import pause
    queue = reopen(isolated_repos)
    item = QueueItem(phone=PHONE)
    queue.add(item)
    assert queue.get_next().job_id == item.job_id
    before = job(item.job_id)
    assert before["status"] == "in_progress" and before["session_uuid"] is None
    pause(isolated_repos.path)
    with pytest.raises(QueueRejected, match="rollback_admission_paused"):
        queue.admit_start(QueueItem(phone=PHONE), str(uuid4()))
    assert job(item.job_id) == before
    assert outbound_session.current() is None
    # Operator resolves the already claimed item; ordinary pause never silently
    # releases an uncertain session or consumes another attempt.
    queue.mark_failed(PHONE, "operator_cancelled_before_originate")
    assert job(item.job_id)["status"] == "failed"
