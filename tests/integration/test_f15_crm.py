"""F15 offline typed CRM operations; no external CRM or telephony."""
import socket
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from voice_studio import crm
from voice_studio.app import create_app
from voice_studio.storage import StudioDB
from tests.integration.test_f07_recording import env,signin,P
from tests.integration.test_f09_duplex import ready
from tests.integration.test_f10_simulation import published,run,turn
from tests.integration.test_f12_experiments import expect
from tests.integration.test_f13_experience import collect,event

C=P+"/crm"
PHONE="+12025550101"

@pytest.fixture
def client(env):
    with TestClient(create_app(env[0]),base_url="https://localhost") as c:
        yield c

def binding(c,h,org):
    b={"id":str(uuid4()),"portal":"synthetic","external_org":"fixture"}
    return expect(c.post(C+"/bindings",headers=h,json={"org_id":org,"binding":b}),201)

def op(b,kind="read_contact",fields=None,**changes):
    return dict(operation_id=str(uuid4()),binding_id=b["id"],portal=b["portal"],
                external_org=b["external_org"],kind=kind,
                fields={"identity":PHONE} if fields is None else fields)|changes

def post(c,h,org,x,status=201,path="/operations"):
    return expect(c.post(C+path,headers=h,json={"org_id":org,"operation":x}),status)

def recover(c,h,org,x,action="readback",status=200):
    return expect(c.post(C+"/operations/"+x["operation_id"]+"/"+action,
                         headers=h,json={"org_id":org}),status)

def test_strict_operation_models():
    b={"id":str(uuid4()),"portal":"synthetic","external_org":"fixture"}
    valid=[("read_contact",{"identity":"+1 (202) 555-0101"}),
           ("read_deal",{"deal_id":"D1"}),
           ("stage_result",{"identity":PHONE,"deal_id":"D1","stage":"won","amount_micro_rub":123}),
           ("deliver_recording",{"identity":PHONE,"session_id":str(uuid4()),"asset_id":str(uuid4()),"asset_digest":"a"*64}),
           ("reconcile",{"deal_id":"D1"})]
    for kind,fields in valid:
        x=crm.Operation.model_validate(op(b,kind,fields))
        assert x.kind==kind
        with pytest.raises(ValidationError):
            crm.Operation.model_validate(op(b,kind,fields|{"arbitrary":"forbidden"}))
    assert crm.Operation.model_validate(op(b,"reconcile",{"deal_id":"D1"})).fields["read_only"] is True
    for changes in ({"operation_id":"not-uuid"},{"portal":"https://example.test"},{"kind":"live"},
                    {"fields":{"identity":"123"}},{"fields":{"identity":PHONE,"url":"https://example.test"}},
                    {"kind":"reconcile","fields":{"deal_id":"D1","read_only":False}},
                    {"kind":"stage_result","fields":{"identity":PHONE,"deal_id":"D1","stage":"won","amount_micro_rub":1.5}},
                    {"kind":"stage_result","fields":{"identity":PHONE,"deal_id":"D1","stage":"won","amount_micro_rub":-1}}):
        with pytest.raises(ValidationError):
            crm.Operation.model_validate(op(b,**changes))

def test_binding_scope_and_digest_conflict(client,env):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org)
    raw={k:b[k] for k in ("id","portal","external_org")}
    assert expect(client.post(C+"/bindings",headers=h,json={"org_id":org,"binding":raw}),201)==b
    expect(client.post(C+"/bindings",headers=h,json={"org_id":org,"binding":raw|{"portal":"other"}}),409)
    post(client,h,org,op(b,portal="other"),422)
    post(client,h,org,op(b,external_org="other"),422)
    post(client,h,org,op(b,binding_id=str(uuid4())),404)

def test_operation_idempotency_and_applied_readback(client,env):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org)
    x=op(b,"stage_result",{"identity":PHONE,"deal_id":"D1","stage":"won","amount_micro_rub":123})
    a=post(client,h,org,x)
    assert a["status"]=="applied" and a["attempt"]==2
    assert a["adapter"]=="fake" and a["offline_only"]
    assert a["readback"]["operation_id"]==x["operation_id"]
    assert a["readback"]["simulated"] is True
    assert post(client,h,org,x)==a
    post(client,h,org,x|{"fields":x["fields"]|{"amount_micro_rub":124}},409)
    assert recover(client,h,org,x)==recover(client,h,org,x,"retry")==a
    with env[0].connection() as conn:
        assert conn.execute("SELECT count(*) FROM offline_crm_operations").fetchone()[0]==1
        assert conn.execute("SELECT count(*) FROM offline_crm_attempts").fetchone()[0]==2
        assert conn.execute("SELECT count(*) FROM audit_log WHERE action='crm_applied' AND entity_id=?",(x["operation_id"],)).fetchone()[0]==1

def test_unknown_mutation_not_retried_without_readback(client,env,monkeypatch):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org)
    x=op(b,"stage_result",{"identity":PHONE,"deal_id":"D1","stage":"won","amount_micro_rub":123})
    calls=[]
    def uncertain(self,conn,org,operation):
        calls.append(operation.operation_id)
        return "applied",{"operation_id":"wrong"}
    monkeypatch.setattr(crm.FakeCrmAdapter,"execute",uncertain)
    a=post(client,h,org,x)
    assert a["status"]=="unknown" and a["readback"] is None
    assert post(client,h,org,x)==a
    assert recover(client,h,org,x)["status"]=="unknown"
    assert recover(client,h,org,x,"retry")["status"]=="unknown"
    assert calls==[x["operation_id"]]
    monkeypatch.setattr(crm.FakeCrmAdapter,"readback",lambda self,conn,org,operation:
                        {"operation_id":operation.operation_id,"simulated":True,"fields":operation.fields})
    assert recover(client,h,org,x)["status"]=="applied"
    assert calls==[x["operation_id"]]

def test_safe_read_retry_after_unknown(client,env,monkeypatch):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org);x=op(b)
    def unavailable(*args):
        raise RuntimeError("synthetic adapter timeout")
    with monkeypatch.context() as patch:
        patch.setattr(crm.FakeCrmAdapter,"execute",unavailable)
        assert post(client,h,org,x)["status"]=="unknown"
    assert recover(client,h,org,x)["status"]=="unknown"
    a=recover(client,h,org,x,"retry")
    assert a["status"]=="applied" and a["readback"]["found"] is False
    assert a["readback"]["record"] is None

def test_concurrent_operation_dedup(client,env):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org)
    x=crm.Operation.model_validate(op(b));db=env[0];gate=Barrier(2)
    def worker(_):
        independent=StudioDB(db.path,protected=db.protected)
        gate.wait(timeout=15)
        with independent.connection(write=True) as conn:
            return crm.execute(conn,env[2]["owner"],org,x,str(uuid4()))
    with ThreadPoolExecutor(max_workers=2) as pool:
        a,b=list(pool.map(worker,range(2)))
    assert a==b
    with db.connection() as conn:
        assert conn.execute("SELECT count(*) FROM offline_crm_operations").fetchone()[0]==1
        assert conn.execute("SELECT count(*) FROM offline_crm_attempts").fetchone()[0]==2

def test_reconcile_default_read_only(client,env):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org)
    x=op(b,"reconcile",{"deal_id":"D1"})
    a=post(client,h,org,x,path="/reconcile")
    assert a["input"]["fields"]["read_only"] is True
    assert a["readback"]["found"] is False
    post(client,h,org,x|{"fields":{"deal_id":"D1","read_only":False}},422,path="/reconcile")
    post(client,h,org,op(b),422,path="/reconcile")
    with env[0].connection() as conn:
        for table in ("offline_crm_outcomes","offline_crm_confirmations","offline_financial_attribution"):
            assert conn.execute("SELECT count(*) FROM "+table).fetchone()[0]==0

def test_deliver_recording_pinned_synthetic_only(client,env,published):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org);_,_,m=published
    sim=run(client,h,m,[turn("unknown")])
    asset=m["entries"][0]
    f={"identity":PHONE,"session_id":sim["id"],"asset_id":asset["pcm_id"],"asset_digest":asset["pcm_sha256"]}
    post(client,h,org,op(b,"deliver_recording",f),404)
    collect((client,h),org,[event(identity=PHONE,session_id=sim["id"],version_id=m["version_id"],
            graph_digest=m["graph_digest"],manifest_digest=m["digest"])])
    post(client,h,org,op(b,"deliver_recording",f|{"session_id":str(uuid4())}),404)
    post(client,h,org,op(b,"deliver_recording",f|{"asset_digest":"0"*64}),422)
    a=post(client,h,org,op(b,"deliver_recording",f))
    assert a["status"]=="applied" and a["readback"]["simulated"]
    assert a["readback"]["fields"]==f

def test_roles_csrf_scope_and_immutability(client,env):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org);x=op(b)
    post(client,h,org,x)
    expect(client.post(C+"/operations",json={"org_id":org,"operation":x}),403)
    for role,read,write in (("manager",200,403),("dictor",403,403),("foreign",404,404),("admin",200,201)):
        with TestClient(create_app(env[0]),base_url="https://localhost") as c:
            headers=signin(c,role)
            for path in ("/bindings","/operations","/outcomes","/finance/report"):
                expect(c.get(C+path,params={"org_id":org}),read)
            post(c,headers,org,op(b),write)
    for table in ("offline_crm_bindings","offline_crm_operations","offline_crm_attempts"):
        with pytest.raises(sqlite3.IntegrityError):
            with env[0].connection(write=True) as conn:
                conn.execute("DELETE FROM "+table)

def test_no_network_no_live(client,env,monkeypatch):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org);x=op(b)
    def blocked(*args,**kwargs):
        raise AssertionError("network forbidden")
    # Block internet connections, not asyncio's local wakeup socketpair.
    monkeypatch.setattr(socket.socket,"connect",blocked)
    monkeypatch.setattr(socket,"create_connection",blocked)
    a=post(client,h,org,x)
    assert a["status"]=="applied"
    for path in ("/originate","/esl","/start-call","/crm/live/start"):
        expect(client.post(P+path,headers=h,json={}),404)
    with env[0].connection(write=True) as conn:
        with pytest.raises(HTTPException) as exc:
            crm.execute(conn,env[2]["owner"],org,crm.Operation.model_validate(op(b)),str(uuid4()),crm.LiveCrmAdapter())
        assert exc.value.status_code==409
        with pytest.raises(HTTPException) as exc:
            crm.recover(conn,env[2]["owner"],org,x["operation_id"],str(uuid4()),adapter=crm.LiveCrmAdapter())
        assert exc.value.status_code==409


# F15b.2: real F11/F12 fixtures; no fabricated assignment or publication rows.
import time
from tests.integration import test_f11_campaigns as f11
from tests.integration import test_f12_experiments as f12
from tests.integration.test_f12_experiments import variants

def campaign_fixture(c,h,env,published,contacts=None):
    row=f11.create((c,h),env,published,budget_micro_rub=900000,
                   planned_micro_rub_per_contact=100000)
    f11.import_rows((c,h),row,contacts or [f11.basis(identity=PHONE),f11.basis(2)])
    f11.run((c,h),row,f11.request(row,"assign"))
    return row

def outcome(b,campaign=None,**changes):
    return dict(operation_id=str(uuid4()),binding_id=b["id"],deal_id="D1",stage="won",
                identity=PHONE,amount_micro_rub=500000,source="manual_import",
                campaign_id=campaign["id"] if campaign else None,occurred_at=int(time.time()))|changes

def import_result(c,h,org,x,status=201):
    return expect(c.post(C+"/outcomes",headers=h,json={"org_id":org,"outcome":x}),status)

def confirm_result(c,h,org,x,status=200,**changes):
    return expect(c.post(C+"/outcomes/"+x["operation_id"]+"/confirm",headers=h,
                         json={"org_id":org,"expected_digest":x["digest"]}|changes),status)

def report(c,org,status=200,**filters):
    return expect(c.get(C+"/finance/report",params={"org_id":org}|filters),status)

def test_outcome_import_links_and_validation(client,env,published):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org)
    campaign=campaign_fixture(client,h,env,published)
    x=outcome(b,campaign)
    for changes,code in (({"campaign_id":None},422),({"campaign_id":str(uuid4())},404),
                         ({"experiment_id":str(uuid4())},404),({"identity":"+12025550999"},404),
                         ({"session_id":str(uuid4())},404),({"amount_micro_rub":-1},422),
                         ({"amount_micro_rub":1.5},422),({"stage":"invented"},422),
                         ({"source":"live"},422),({"status":"confirmed"},422),
                         ({"binding_id":str(uuid4())},404),({"occurred_at":4102444800},422)):
        import_result(client,h,org,x|changes,code)
    a=import_result(client,h,org,x)
    assert a["status"]=="pending" and a["confirmation"] is None
    assert a["payload"]["identity"]==PHONE and a["campaign_id"]==campaign["id"]
    assert import_result(client,h,org,x)==a
    import_result(client,h,org,x|{"amount_micro_rub":1},409)
    assert expect(client.get(C+"/outcomes",params={"org_id":org}),200)["items"]==[a]
    assert report(client,org)["total"]["revenue_micro_rub"] is None
    # Fake import must reference a previously applied exact typed operation.
    fake=outcome(b,campaign,source="fake",deal_id="D2")
    import_result(client,h,org,fake,404)
    fields={k:fake[k] for k in ("identity","deal_id","stage","amount_micro_rub")}
    post(client,h,org,op(b,"stage_result",fields,operation_id=fake["operation_id"]))
    import_result(client,h,org,fake|{"amount_micro_rub":2},409)
    assert import_result(client,h,org,fake)["status"]=="pending"

def test_confirmation_roles_digest_and_immutable_audit(client,env,published):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org)
    campaign=campaign_fixture(client,h,env,published)
    a=import_result(client,h,org,outcome(b,campaign))
    expect(client.post(C+"/outcomes/"+a["operation_id"]+"/confirm",
                       json={"org_id":org,"expected_digest":a["digest"]}),403)
    confirm_result(client,h,org,a,409,expected_digest="0"*64)
    for role,code in (("manager",403),("dictor",403),("foreign",404)):
        with TestClient(create_app(env[0]),base_url="https://localhost") as other:
            hh=signin(other,role)
            confirm_result(other,hh,org,a,code)
            import_result(other,hh,org,outcome(b,campaign),code)
    confirmed=confirm_result(client,h,org,a)
    assert confirmed["status"]=="confirmed"
    assert confirm_result(client,h,org,a)==confirmed
    confirm_result(client,h,org,a,409,expected_digest="0"*64)
    assert import_result(client,h,org,a["payload"])==confirmed
    duplicate=import_result(client,h,org,outcome(b,campaign))
    confirm_result(client,h,org,duplicate,409)
    assert expect(client.get(C+"/outcomes",params={"org_id":org}),200)["items"]
    with env[0].connection() as conn:
        assert conn.execute("SELECT count(*) FROM offline_crm_confirmations").fetchone()[0]==1
        assert conn.execute("SELECT count(*) FROM offline_financial_attribution").fetchone()[0]==1
        assert conn.execute("SELECT count(*) FROM audit_log WHERE entity_id=? AND action='crm_outcome_confirm'",
                            (a["operation_id"],)).fetchone()[0]==1
    for table in ("offline_crm_outcomes","offline_crm_confirmations","offline_financial_attribution"):
        for sql in ("DELETE FROM "+table,"UPDATE "+table+" SET operation_id=operation_id"):
            with pytest.raises(sqlite3.IntegrityError):
                with env[0].connection(write=True) as conn:conn.execute(sql)
    # A separate administrator can confirm another deal.
    second=import_result(client,h,org,outcome(b,campaign,deal_id="D2"))
    with TestClient(create_app(env[0]),base_url="https://localhost") as admin:
        ha=signin(admin,"admin")
        assert confirm_result(admin,ha,org,second)["status"]=="confirmed"

def test_campaign_finance_known_unknown_and_budget_cap(client,env,published):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org)
    campaign=campaign_fixture(client,h,env,published)
    cid=campaign["id"]
    baseline=report(client,org,campaign_id=cid)["total"]
    assert baseline["campaign_assigned"]==2 and baseline["campaign_answered"] is None
    assert baseline["cost_micro_rub"]==200000 and baseline["planned_seconds"]==60
    assert baseline["budget_cap_micro_rub"]==900000
    assert baseline["actual_debit_micro_rub"] is None and baseline["actual_cash_received_micro_rub"] is None
    assert baseline["revenue_micro_rub"] is None and baseline["margin_micro_rub"] is None
    a=import_result(client,h,org,outcome(b,campaign))
    assert report(client,org,campaign_id=cid)["total"]==baseline
    confirm_result(client,h,org,a)
    r=report(client,org,campaign_id=cid)
    t=r["total"]
    assert t["confirmed_known_amounts"]==1 and t["confirmed_unknown_amounts"]==0
    assert t["revenue_micro_rub"]==500000 and t["margin_micro_rub"]==300000
    assert r["campaigns"][0]["revenue_micro_rub"]==500000
    # Two deals for one assignment must not multiply its planned cost.
    other=import_result(client,h,org,outcome(b,campaign,deal_id="D2",amount_micro_rub=700000))
    confirm_result(client,h,org,other)
    t=report(client,org,campaign_id=cid)["total"]
    assert t["cost_micro_rub"]==200000 and t["revenue_micro_rub"]==1200000
    assert t["margin_micro_rub"]==1000000
    unknown=import_result(client,h,org,outcome(b,campaign,deal_id="D3",amount_micro_rub=None))
    confirm_result(client,h,org,unknown)
    t=report(client,org,campaign_id=cid)["total"]
    assert t["confirmed_known_amounts"]==2 and t["confirmed_unknown_amounts"]==1
    assert t["known_revenue_micro_rub"]==1200000
    assert t["revenue_micro_rub"] is None and t["margin_micro_rub"] is None
    assert t["actual_debit_micro_rub"] is None and t["budget_cap_micro_rub"]==900000
    assert report(client,org,campaign_id=cid,from_at=4102444800)["total"]["cost_micro_rub"] is None
    assert report(client,org,campaign_id=cid,from_at=4102444800)["total"]["revenue_micro_rub"] is None
    report(client,org,404,campaign_id=str(uuid4()))
    report(client,org,422,from_at=20,to_at=10)
    report(client,org,422,arm="A")
    with env[0].connection() as conn:
        assert conn.execute("SELECT count(*) FROM offline_campaign_assignments WHERE campaign_id=?",(cid,)).fetchone()[0]==2
        assert conn.execute("SELECT sum(planned_micro_rub) FROM offline_campaign_assignments WHERE campaign_id=?",(cid,)).fetchone()[0]==200000

def test_experiment_finance_denominators_and_missing_cost(client,env,variants):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org)
    exp=f12.create((client,h),env,variants)
    a=f12.assign_api((client,h),exp,101)
    second=f12.assign_api((client,h),exp,102)
    f12.observe_api((client,h),exp,f12.observation(101,a["assigned_at"]))
    f12.observe_api((client,h),exp,f12.observation(102,second["assigned_at"],answered=False,converted=False))
    x=outcome(b,experiment_id=exp["id"],identity=a["identity"])
    pending=import_result(client,h,org,x)
    confirm_result(client,h,org,pending)
    r=report(client,org,experiment_id=exp["id"])
    t=r["total"]
    assert t["experiment_assigned"]==2 and t["experiment_answered"]==1
    assert t["campaign_assigned"]==0 and t["campaign_answered"] is None
    assert t["confirmed_known_amounts"]==1 and t["revenue_micro_rub"]==500000
    assert t["cost_micro_rub"] is None and t["planned_seconds"] is None and t["margin_micro_rub"] is None
    assert t["budget_cap_micro_rub"] is None
    arm=report(client,org,experiment_id=exp["id"],arm=a["arm"])["total"]
    assert arm["experiment_assigned"]==sum(v["arm"]==a["arm"] for v in (a,second))
    assert arm["experiment_answered"]==1 and arm["revenue_micro_rub"]==500000
    assert r["experiments"][0]["experiment_assigned"]==2
    assert sum(v["experiment_assigned"] for v in r["arms"])==2
    report(client,org,404,experiment_id=str(uuid4()))
    report(client,org,404,experiment_id=exp["id"],arm="missing")
    with env[0].connection() as conn:
        ledger=conn.execute("SELECT * FROM offline_financial_attribution WHERE operation_id=?",
                            (x["operation_id"],)).fetchone()
        assert ledger["cost_micro_rub"] is None and ledger["margin_micro_rub"] is None

def test_confirmed_non_won_not_revenue_and_reconcile_readback(client,env,published,monkeypatch):
    h=signin(client,"owner");org=env[1];b=binding(client,h,org)
    campaign=campaign_fixture(client,h,env,published)
    attempted=[]
    def blocked(*args,**kwargs):
        attempted.append(True)
        raise AssertionError("network forbidden")
    monkeypatch.setattr(socket.socket,"connect",blocked)
    monkeypatch.setattr(socket,"create_connection",blocked)
    for stage in ("open","lost"):
        x=import_result(client,h,org,outcome(b,campaign,stage=stage))
        confirm_result(client,h,org,x)
    t=report(client,org,campaign_id=campaign["id"])["total"]
    assert t["confirmed_outcomes"]==2 and t["confirmed_won"]==0
    assert t["revenue_micro_rub"] is None and t["margin_micro_rub"] is None
    read=post(client,h,org,op(b,"reconcile",{"deal_id":"D1"}),path="/reconcile")
    assert read["status"]=="applied" and read["readback"]["found"]
    assert read["readback"]["record"]["stage"] in {"open","lost"}
    assert report(client,org,campaign_id=campaign["id"])["total"]==t
    assert not attempted
