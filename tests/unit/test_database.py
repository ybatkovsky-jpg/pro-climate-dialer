"""Actual repository CRUD, integrity and scheduling regressions on private SQLite."""
import sqlite3
import time
import pytest
import middleware.database as database
from middleware.models import CallRecord, Deal, DealStatus, MessageRecord, init_db


@pytest.fixture
def repos(tmp_path, monkeypatch):
    path = str(tmp_path / "test.sqlite")
    init_db(path)
    monkeypatch.setattr(database, "DB_PATH", path)
    return database.CallRepository(), database.DealRepository(), database.MessageRepository(), path


def test_initialization_and_reinitialization_preserve_data(repos):
    calls, deals, messages, path = repos
    identifier = deals.create(Deal(phone="79000000000", bitrix_deal_id="42"))
    init_db(path)
    assert deals.get_by_id(identifier).bitrix_deal_id == "42"
    with database.get_connection() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"calls", "deals", "messages", "def_codes"} <= tables
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_deal_roundtrip_and_updates(repos):
    _, deals, _, _ = repos
    identifier = deals.create(Deal(bitrix_deal_id="42", phone="79000000000", contact_name="Тест"))
    deal = deals.get_by_bitrix_id("42")
    assert deal.id == identifier
    assert deal.contact_name == "Тест"
    deal.notes = "Уточнить площадь"
    deal.status = DealStatus.IN_PROGRESS.value
    deals.update(deal)
    assert deals.get_by_phone(deal.phone).notes == deal.notes
    assert deals.get_by_status("in_progress")[0].id == identifier
    assert deals.get_by_id(999) is None
    assert deals.get_by_bitrix_id("missing") is None


def test_call_roundtrip_and_status_update(repos):
    calls, deals, _, _ = repos
    deal = deals.create(Deal(phone="79000000000"))
    record = CallRecord(call_id="call-1", phone="79000000000", deal_id=deal, scenario="follow_up")
    record.intents = ["question", "refusal"]
    identifier = calls.create(record)
    assert calls.get_pending()[0].id == identifier
    assert calls.get_by_call_id("call-1").intents == record.intents
    record.status = "completed"
    record.outcome = "refusal"
    record.duration_s = 42.5
    record.ttfa_ms = 900
    record.turns = 3
    calls.update(record)
    saved = calls.get_by_call_id("call-1")
    assert (saved.status, saved.outcome, saved.duration_s, saved.ttfa_ms, saved.turns) == (
        "completed", "refusal", 42.5, 900, 3)
    assert calls.get_pending() == []
    assert calls.get_by_call_id("unknown") is None


def test_duplicate_call_uuid_is_rejected_without_overwrite(repos):
    calls, _, _, _ = repos
    calls.create(CallRecord(call_id="unique", phone="79000000000"))
    with pytest.raises(sqlite3.IntegrityError):
        calls.create(CallRecord(call_id="unique", phone="79000000001"))
    assert calls.get_by_call_id("unique").phone == "79000000000"


def test_invalid_foreign_keys_rollback(repos):
    calls, _, messages, _ = repos
    with pytest.raises(sqlite3.IntegrityError):
        calls.create(CallRecord(call_id="orphan", deal_id=999))
    with pytest.raises(sqlite3.IntegrityError):
        messages.create(MessageRecord(deal_id=999, text="orphan"))
    assert calls.get_by_call_id("orphan") is None


def test_history_ties_are_deterministic(repos):
    calls, deals, messages, _ = repos
    phone = "79000000000"
    first = deals.create(Deal(phone=phone))
    second = deals.create(Deal(phone=phone))
    for n in range(5):
        calls.create(CallRecord(call_id=f"call-{n}", phone=phone, deal_id=first))
        messages.create(MessageRecord(deal_id=first, text=str(n)))
    # Force same timestamp, as the schema stores default time in seconds.
    with database.get_connection() as conn:
        for table in ("calls", "deals", "messages"):
            conn.execute(f"UPDATE {table} SET created_at=100")
        conn.commit()
    assert deals.get_by_phone(phone).id == second
    assert [r.call_id for r in calls.get_by_phone(phone, 3)] == ["call-4", "call-3", "call-2"]
    assert [r.call_id for r in calls.get_pending(2)] == ["call-0", "call-1"]
    assert [m.text for m in messages.get_by_deal(first, 2)] == ["4", "3"]


def test_callbacks_respect_status_and_explicit_cutoff(repos):
    _, deals, _, _ = repos
    scheduled = DealStatus.CALLBACK_SCHEDULED.value
    first = deals.create(Deal(status=scheduled, callback_at=10))
    second = deals.create(Deal(status=scheduled, callback_at=10))
    deals.create(Deal(status=scheduled, callback_at=20))
    deals.create(Deal(status=scheduled))
    deals.create(Deal(status="new", callback_at=5))
    assert deals.get_due_callbacks(now=0) == []
    assert [d.id for d in deals.get_due_callbacks(now=10)] == [first, second]
    assert len(deals.get_due_callbacks(now=20)) == 3


def test_metrics_empty_and_nonempty(repos):
    calls, _, _, _ = repos
    assert calls.get_stats() == {"total_calls": 0, "outcomes": {}, "avg_duration_s": 0, "avg_ttfa_ms": 0}
    calls.create(CallRecord(call_id="a", outcome="refusal", duration_s=20, ttfa_ms=800))
    calls.create(CallRecord(call_id="b", outcome="refusal", duration_s=40, ttfa_ms=1000))
    calls.create(CallRecord(call_id="c", outcome="error"))
    result = calls.get_stats()
    assert result == {"total_calls": 3, "outcomes": {"refusal": 2, "error": 1},
                      "avg_duration_s": 30, "avg_ttfa_ms": 900}
    assert calls.get_stats(since=time.time()+3600)["total_calls"] == 0


def test_messages_are_linked_only_to_requested_deal(repos):
    _, deals, messages, _ = repos
    first = deals.create(Deal(phone="79000000000"))
    second = deals.create(Deal(phone="79000000001"))
    mid = messages.create(MessageRecord(deal_id=first, direction="inbound",
        channel="telegram", phone="79000000000", text="Нужен кондиционер"))
    messages.create(MessageRecord(deal_id=second, text="other"))
    result = messages.get_by_deal(first)
    assert len(result) == 1
    assert result[0].id == mid
    assert result[0].text == "Нужен кондиционер"
    assert result[0].direction == "inbound"


def test_migrate_previous_schema_preserves_data_and_is_idempotent(tmp_path, monkeypatch):
    from middleware.models import SCHEMA_SQL
    path = str(tmp_path / "previous.sqlite")
    previous = SCHEMA_SQL.replace("    recording_path TEXT NOT NULL DEFAULT '',\n", "").replace(
        "    recording_error TEXT NOT NULL DEFAULT '',\n", "")
    with sqlite3.connect(path) as conn:
        conn.executescript(previous)
        conn.execute("INSERT INTO deals(id,phone,notes) VALUES(7,'79000000001','old deal')")
        conn.execute("INSERT INTO calls(id,call_id,phone,deal_id,outcome) VALUES(11,'old','79000000001',7,'appointment')")
        conn.execute("INSERT INTO messages(id,deal_id,text) VALUES(13,7,'old message')")
        assert "recording_path" not in {r[1] for r in conn.execute("PRAGMA table_info(calls)")}
    monkeypatch.setattr(database, "DB_PATH", path)
    init_db(path)
    repo = database.CallRepository()
    old = repo.get_by_call_id("old")
    assert (old.id, old.deal_id, old.outcome, old.recording_path, old.recording_error) == (11, 7, "appointment", "", "")
    new = CallRecord(call_id="new", phone=old.phone, deal_id=7, recording_path="/private/new.wav")
    assert repo.create(new) > old.id
    new.recording_error = "RuntimeError"
    repo.update(new)
    with sqlite3.connect(path) as conn:
        version = conn.execute("PRAGMA schema_version").fetchone()[0]
        assert {r[1] for r in conn.execute("PRAGMA table_info(calls)")} >= {"recording_path", "recording_error"}
    init_db(path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA schema_version").fetchone()[0] == version
        assert conn.execute("SELECT notes FROM deals WHERE id=7").fetchone() == ("old deal",)
        assert conn.execute("SELECT text FROM messages WHERE id=13").fetchone() == ("old message",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert repo.get_by_call_id("old") == old
    saved = repo.get_by_call_id("new")
    assert saved.recording_path == "/private/new.wav"
    assert saved.recording_error == "RuntimeError"
