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
