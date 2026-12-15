"""C03 accounting invariants; no live billing."""
import pytest
from uuid import uuid4
from core.voice_budget import VoiceBudget,BudgetExceeded
from core.voice_cost import Rate
from core import voice_accounting as a

@pytest.fixture
def budget(tmp_path):
    b=VoiceBudget(tmp_path/"state.sqlite")
    b.initialize()
    b.configure_period("test",100)
    with b._transaction() as db:
        a.register(db,"v1",0,100,{"telephony":Rate("ms",1000,"0.000001",False)})
        a.register(db,"v2",100,200,{"telephony":Rate("ms",1000,"0.000002",False)})
    return b

def reserve(b,uid,at=99,rev="v1",hold=100):
    with b._transaction() as db:
        b.reserve_in_transaction(db,uid,"test",rev,hold,effective_at=at)

def finish(b,uid,count,charge):
    with b._transaction() as db:
        a.terminal(db,uid)
        return a.reconcile(db,uid,count,[{"meter":"telephony","unit":"ms","count":count,"charged_micro":charge,"source_id":"cdr-1"}],"operator CDR")

@pytest.mark.parametrize("at,rev,expected",[(99,"v1",1),(100,"v2",2)])
def test_historical_rate(budget,at,rev,expected):
    uid=str(uuid4())
    reserve(budget,uid,at,rev)
    assert finish(budget,uid,1000,expected)["estimate_micro"]==expected

@pytest.mark.parametrize("at,rev",[(200,"v2"),(100,"v1")])
def test_no_effective_tariff_rolls_back(budget,at,rev):
    with pytest.raises(ValueError):
        reserve(budget,str(uuid4()),at,rev)
    assert budget.summary("test")["reserved_micro"]==0

def test_exact_limit_plus_one(budget):
    uid=str(uuid4())
    reserve(budget,uid)
    with pytest.raises(BudgetExceeded):
        reserve(budget,str(uuid4()),hold=1)
    assert finish(budget,uid,1000,100)["confirmed_micro"]==100
    assert budget.summary("test")["available_micro"]==0

def test_overrun_recorded_blocks_new_call(budget):
    uid=str(uuid4())
    reserve(budget,uid)
    assert finish(budget,uid,1000,101)["reason"]=="budget_overrun"
    assert budget.summary("test")["available_micro"]==-1
    with pytest.raises(BudgetExceeded):
        reserve(budget,str(uuid4()),hold=1)

def test_zero_explicit_and_restart(budget):
    uid=str(uuid4())
    reserve(budget,uid)
    b=VoiceBudget(budget.path)
    b.initialize()
    assert finish(b,uid,0,0)["confirmed_micro"]==0
    assert finish(b,uid,0,0)["confirmed_micro"]==0
    assert b.summary("test")["available_micro"]==100

def test_missing_charge_retains_hold(budget):
    uid=str(uuid4())
    reserve(budget,uid)
    row=finish(budget,uid,1,None)
    assert row["estimate_micro"]==1
    assert row["confirmed_micro"] is None and row["status"]=="unconfirmed"
    assert budget.summary("test")["reserved_micro"]==100
    assert finish(budget,uid,1,1)["confirmed_micro"]==1
    assert budget.summary("test")["available_micro"]==99

def test_immutable_revision_and_overlap(budget):
    with budget._transaction() as db:
        with pytest.raises(ValueError):
            a.register(db,"v1",0,100,{"telephony":Rate("ms",1,"1",False)})
        with pytest.raises(ValueError):
            a.register(db,"v3",50,150,{"telephony":Rate("ms",1,"1",False)})

def test_middleware_hold_and_terminal(isolated_repos,monkeypatch):
    from middleware import outbound_session
    from middleware.models import CallRecord
    b=VoiceBudget(isolated_repos.path)
    b.configure_period("test",100)
    import time
    now=int(time.time())
    with b._transaction() as db:
        a.register(db,"v1",now-10,now+100,{"telephony":Rate("ms",1000,"0.000001",False)})
    monkeypatch.setenv("DIALER_REQUIRE_VERSIONED_TARIFF","1")
    uid=str(uuid4())
    outbound_session.claim(uid,phone="79001234567",scenario="cold_call",budget_hold=("test","v1",100))
    isolated_repos.calls.create(CallRecord(call_id=uid,phone="79001234567"))
    outbound_session.transition(uid,"terminal")
    assert outbound_session.release_completed(uid)
    assert finish(b,uid,1000,1)["confirmed_micro"]==1


def test_d06_budget_exact_integer_aggregate_with_many_rows(tmp_path):
    b = VoiceBudget(tmp_path / "budget.sqlite")
    b.initialize()
    b.configure_period("test", 10000)
    b.configure_period("other", 10000)
    with b._transaction() as db:
        db.executemany("INSERT INTO voice_budget_call VALUES (?,?,?,?,?)",
                       [(str(i), "test", "v1", 10, 5 if i % 2 else None)
                        for i in range(1000)])
        db.execute("INSERT INTO voice_budget_call VALUES ('other','other','v1',10000,NULL)")
        # 500 settled at 5, 500 retained at 10; 2500 remains exactly.
        b.reserve_in_transaction(db, "last", "test", "v1", 2500)
        with pytest.raises(BudgetExceeded):
            b.reserve_in_transaction(db, "excess", "test", "v1", 1)
    assert b.summary("test")["available_micro"] == 0
    assert b.summary("other")["available_micro"] == 0


def test_d06_budget_overflow_rejects_without_losing_historical_charge(tmp_path):
    from core.voice_cost import MAX_MICRORUB
    b = VoiceBudget(tmp_path / "budget.sqlite")
    b.initialize()
    b.configure_period("test", MAX_MICRORUB)
    # Legitimate individually bounded final charges can collectively exceed
    # int64 after overruns; the admission gate must fail closed.
    with b._transaction() as db:
        db.executemany("INSERT INTO voice_budget_call VALUES (?,?,?,?,?)",
                       [(str(i), "test", "v1", 1, MAX_MICRORUB) for i in range(1000)])
        with pytest.raises(BudgetExceeded):
            b.reserve_in_transaction(db, "overrun", "test", "v1", 0)
    assert b.summary("test")["settled_micro"] == 1000 * MAX_MICRORUB
    assert b.summary("test")["unresolved"] == 0


def test_d06_budget_scaling_profile(tmp_path):
    """Measure old vs new query on the real schema; do not gate wall-clock noise."""
    import time
    import json
    from core.latency_metrics import LatencySamples
    b = VoiceBudget(tmp_path / "profile.sqlite")
    b.initialize()
    b.configure_period("test", 10000000000)
    report = []
    with b._transaction() as db:
        for size in (100, 500, 1000):
            count = db.execute("SELECT count(*) FROM voice_budget_call").fetchone()[0]
            db.executemany("INSERT INTO voice_budget_call VALUES (?,?,?,?,?)",
                           [(str(i), "test", "v1", 5000000, None) for i in range(count, size)])
            old, new, real = (LatencySamples(capacity=100) for _ in range(3))
            for _ in range(100):
                t = time.perf_counter_ns()
                result = sum(row[0] for row in db.execute(
                    "SELECT coalesce(settled_micro,reserved_micro) FROM voice_budget_call WHERE period=?", ("test",)))
                old.add((time.perf_counter_ns()-t)/1e6)
                t = time.perf_counter_ns()
                total = db.execute("SELECT coalesce(sum(coalesce(settled_micro,reserved_micro)),0) "
                                   "FROM voice_budget_call WHERE period=?", ("test",)).fetchone()[0]
                new.add((time.perf_counter_ns()-t)/1e6)
                assert total == result == size * 5000000
                db.execute("SAVEPOINT profile_admit")
                t = time.perf_counter_ns()
                b.reserve_in_transaction(db, "probe", "test", "v1", 5000000)
                real.add((time.perf_counter_ns()-t)/1e6)
                db.execute("ROLLBACK TO profile_admit")
                db.execute("RELEASE profile_admit")
            assert db.execute("SELECT count(*) FROM voice_budget_call").fetchone()[0] == size
            report.append({"rows": size, "old_python_sum": old.summary(),
                           "sqlite_sum": new.summary(), "actual_reserve": real.summary()})
    print("D06_BUDGET_PROFILE " + json.dumps(report))
    import os
    from pathlib import Path
    if os.getenv("D06_METRICS_DIR"):
        root = Path(os.environ["D06_METRICS_DIR"])
        root.mkdir(parents=True, exist_ok=True)
        (root / "budget-scaling.json").write_text(json.dumps({"ok": True, "series": report}, indent=2),
                                                  encoding="utf-8")


@pytest.mark.parametrize("column,value", [
    ("reserved_micro", 0.5), ("reserved_micro", "not-an-integer"),
    ("settled_micro", 0.5), ("settled_micro", "not-an-integer"),
])
def test_d06_budget_noninteger_sqlite_history_fails_closed(tmp_path, column, value):
    b = VoiceBudget(tmp_path / "budget.sqlite")
    b.initialize()
    b.configure_period("test", 100)
    b.reserve("historic", "test", "v1", 10)
    with b._transaction() as db:
        db.execute(f"UPDATE voice_budget_call SET {column}=? WHERE session_id='historic'", (value,))
    with pytest.raises(BudgetExceeded, match="invalid stored budget reservation"):
        b.reserve("new", "test", "v1", 1)
    with b._transaction() as db:
        assert db.execute("SELECT session_id FROM voice_budget_call").fetchall() == [("historic",)]
        assert db.execute(f"SELECT {column} FROM voice_budget_call").fetchone()[0] == value


def test_d06_budget_noninteger_limit_fails_closed(tmp_path):
    b = VoiceBudget(tmp_path / "budget.sqlite")
    b.initialize()
    b.configure_period("test", 100)
    with b._transaction() as db:
        db.execute("UPDATE voice_budget_period SET limit_micro='not-an-integer'")
    with pytest.raises(BudgetExceeded, match="invalid stored budget limit"):
        b.reserve("new", "test", "v1", 1)
    with b._transaction() as db:
        assert db.execute("SELECT COUNT(*) FROM voice_budget_call").fetchone()[0] == 0
