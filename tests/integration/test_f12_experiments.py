"""F12 offline experiments: real publications, immutable randomization and reporting."""
import sqlite3
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from voice_studio import experiments as e, repositories as repo
from voice_studio.app import create_app
from voice_studio.graph import Graph
from voice_studio.storage import StudioDB
from tests.integration.test_f07_recording import env,signin,assign,upload,P
from tests.integration.test_f08_pcm import wav as signal_wav
from tests.integration.test_f09_duplex import ready
from tests.integration.test_f10_simulation import published

def expect(r,status):
    assert r.status_code==status,r.text
    return r.json()

@pytest.fixture
def variants(env,published):
    db,g,m=published
    _,org,ids,_,_=env
    # Second immutable version of the same graph with a different revision.
    with db.connection(write=True) as conn:
        raw=g.model_dump()
        raw["revision"]+=1
        saved=repo.update_draft(conn,ids["owner"],g.scenario_id,g.revision,Graph.model_validate(raw),str(uuid4()))
        v=repo.snapshot_version(conn,ids["owner"],g.scenario_id,g.revision+1,saved["graph_digest"],str(uuid4()))
        repo.approve_version(conn,ids["owner"],v["id"],v["graph_digest"],str(uuid4()))
    with TestClient(create_app(db),base_url="https://localhost") as owner, TestClient(create_app(db),base_url="https://localhost") as d:
        ho=signin(owner,"owner");hd=signin(d,"dictor")
        for u in expect(owner.get(P+"/recording/versions/"+v["id"]+"/utterances"),200)["items"]:
            a=assign(owner,ho,v["id"],ids["dictor"],u["id"])
            original=expect(upload(d,hd,a["id"],signal_wav()),201)
            assert expect(owner.post(P+"/audio/assets/"+original["id"]+"/process",headers=ho,json={}),200)["qc_state"]=="passed"
        m2=expect(owner.post(P+"/recording/versions/"+v["id"]+"/prepare",headers=ho,json={}),200)
        assert m2["ready"]
        expect(owner.post(P+"/versions/"+v["id"]+"/publish-offline",headers=ho,json={
            "expected_digest":m2["graph_digest"],"expected_manifest_digest":m2["digest"]}),200)
    return [dict(key=k,version_id=x["version_id"],graph_digest=x["graph_digest"],manifest_digest=x["digest"],
                 weight=1,control=k=="A") for k,x in zip(("A","B"),(m,m2))]

def design(arms,**changes):
    return dict(name="Synthetic F12",hypothesis="Synthetic comparison",seed="fixed-seed",
                arms=arms,strata=["north","south"],window_seconds=60,baseline=.1,mde=.05,
                alpha=.05,power=.8,max_assignments=100,end_at=int(time.time())+86400) | changes

def phone(i):
    return f"+1202555{i:04d}"

@pytest.fixture
def session(env,variants):
    with TestClient(create_app(env[0]),base_url="https://localhost") as c:
        yield c,signin(c,"owner")

def create(session,env,variants,**changes):
    c,h=session
    return expect(c.post(P+"/experiments",headers=h,json={"org_id":env[1],"design":design(variants,**changes)}),201)

def endpoint(row,suffix=""):
    return P+"/experiments/"+row["id"]+suffix

def assign_api(session,row,i,stratum="north",status=201):
    c,h=session
    return expect(c.post(endpoint(row,"/assign"),headers=h,json={"identity":phone(i),"stratum":stratum}),status)

def test_sample_size():
    assert 685<=e.sample_size(.1,.05,.05,.8)<=700
    assert e.sample_size(.1,.05,.05,.9)>e.sample_size(.1,.05,.05,.8)
    assert e.sample_size(.1,.025)>e.sample_size(.1,.05)
    with pytest.raises(ValueError):
        e.sample_size(.98,.05)

def test_randomization_distribution():
    arms=[dict(key=k,version_id=str(uuid4()),graph_digest="a"*64,manifest_digest="b"*64,
               weight=w,control=k=="A") for k,w in (("A",1),("B",3),("C",6))]
    d=e.Design.model_validate(design(arms))
    eid=str(uuid4())
    counts=Counter()
    changed=0
    for i in range(4000):
        a=e.Assign(identity=phone(i),stratum="north")
        first,h=e.randomize(eid,d,a)
        assert e.randomize(eid,d,a)==(first,h)
        counts[first.key]+=1
        other,_=e.randomize(eid,d,e.Assign(identity=a.identity,stratum="south"))
        changed+=other.key!=first.key
    for key,p in (("A",.1),("B",.3),("C",.6)):
        assert abs(counts[key]/4000-p)<.035
    assert 1500<changed<2800
    # Arm ordering is canonical, not dependent on client array order.
    reversed_design=e.Design.model_validate(design(list(reversed(arms))))
    a=e.Assign(identity=phone(0),stratum="north")
    assert e.randomize(eid,d,a)==e.randomize(eid,reversed_design,a)

def test_create_pins_and_immutable_assignment(session,env,variants):
    c,h=session
    row=create(session,env,variants)
    assert row["offline_only"] and not row["live_authorized"]
    assert sum(a["control"] for a in row["design"]["arms"])==1
    assert expect(c.get(endpoint(row)),200)==row
    assert expect(c.get(P+"/experiments",params={"org_id":env[1]}),200)["items"]==[row]
    a=assign_api(session,row,1)
    assert assign_api(session,row,1)==a
    assign_api(session,row,1,"south",409)
    assign_api(session,row,2,"unknown",422)
    other=create(session,env,variants)
    assert assign_api(session,other,1)["experiment_id"]==other["id"]
    assert len(expect(c.get(endpoint(row,"/assignments")),200)["items"])==1
    db=env[0]
    for sql in ("UPDATE offline_experiments SET design_json='{}'",
                "UPDATE offline_experiment_arms SET weight=2",
                "DELETE FROM offline_experiment_assignments"):
        with pytest.raises(sqlite3.IntegrityError):
            with db.connection(write=True) as conn:
                conn.execute(sql)
    bad=[dict(x) for x in variants]
    bad[0]["manifest_digest"]="0"*64
    expect(c.post(P+"/experiments",headers=h,json={"org_id":env[1],"design":design(bad)}),409)
    bad[0]["manifest_digest"]=variants[0]["manifest_digest"]
    bad[0]["control"]=False
    expect(c.post(P+"/experiments",headers=h,json={"org_id":env[1],"design":design(bad)}),422)

def test_concurrent_assign(session,env,variants):
    row=create(session,env,variants)
    db=env[0]
    barrier=Barrier(2)
    def worker(_):
        independent=StudioDB(db.path,protected=db.protected)
        barrier.wait(timeout=15)
        with independent.connection(write=True) as conn:
            return e.assign(conn,env[2]["owner"],row["id"],e.Assign(identity=phone(1),stratum="north"),str(uuid4()))
    with ThreadPoolExecutor(max_workers=2) as pool:
        a,b=list(pool.map(worker,range(2)))
    assert a==b
    with db.connection() as conn:
        assert conn.execute("SELECT count(*) FROM offline_experiment_assignments WHERE experiment_id=?",(row["id"],)).fetchone()[0]==1
        assert conn.execute("SELECT count(*) FROM audit_log WHERE entity_id=? AND action='experiment_assign'",(row["id"],)).fetchone()[0]==1


def observation(i,when,**changes):
    return dict(identity=phone(i),request_key=str(uuid4()),observed_at=when,
                answered=True,converted=True,evidence_ref="synthetic observation") | changes

def observe_api(session,row,body,status=201):
    c,h=session
    return expect(c.post(endpoint(row,"/observe"),headers=h,json=body),status)

def test_outcomes_window_denominators_and_replay(session,env,variants):
    row=create(session,env,variants)
    db=env[0]
    actor=env[2]["owner"]
    eid=row["id"]
    now=int(time.time())
    # Inject deterministic evaluation times; no sleeps or wall-clock race.
    with db.connection(write=True) as conn:
        for i in range(20):
            e.assign(conn,actor,eid,e.Assign(identity=phone(i),stratum="north"),str(uuid4()),now=now-120)
        assignments=[dict(x) for x in conn.execute(
            "SELECT * FROM offline_experiment_assignments WHERE experiment_id=? ORDER BY identity",(eid,))]
        groups={k:[a for a in assignments if a["arm"]==k] for k in ("A","B")}
        assert all(len(g)>=3 for g in groups.values())
    for arm,group in groups.items():
        indexes=[int(a["identity"][-4:]) for a in group]
        a=observation(indexes[0],now-60) # exactly at the inclusive boundary
        first=observe_api(session,row,a)
        assert observe_api(session,row,a)==first
        observe_api(session,row,a|{"converted":False},409)
        observe_api(session,row,a|{"request_key":str(uuid4())},409)
        observe_api(session,row,observation(indexes[1],now-59)) # outside window
        observe_api(session,row,observation(indexes[2],now-100,converted=False))
    observe_api(session,row,observation(99,now),404)
    observe_api(session,row,observation(0,now,answered=False),422)
    with db.connection() as conn:
        report=e.report(conn,actor,eid,now=now)
    for arm in report["arms"]:
        assert arm["assigned"]==len(groups[arm["arm"]])
        assert arm["answered"]==2
        assert arm["converted_in_window"]==1
        assert arm["conversion_assigned"]==pytest.approx(1/arm["assigned"])
        assert arm["conversion_answered"]==.5
        assert arm["mature"]==arm["assigned"]
    assert report["sample_size_equal_groups"]==e.sample_size(.1,.05)
    assert report["mde"]==.05 and report["alpha"]==.05 and report["target_power"]==.8
    assert report["screening_only"] and not report["sample_adequate"]
    assert report["winner"] is None and report["status"]=="open"
    assert not report["live_authorized"]

@pytest.mark.parametrize("critical",["unsafe","opt_out_violation","consent_violation","privacy_violation"])
def test_hard_stop_independent_of_kpi(session,env,variants,critical):
    row=create(session,env,variants)
    a=assign_api(session,row,1)
    b=assign_api(session,row,2)
    body=observation(1,a["assigned_at"],critical=critical)
    saved=observe_api(session,row,body)
    assert observe_api(session,row,body)==saved
    assert assign_api(session,row,1)==a
    assign_api(session,row,3,status=409)
    observe_api(session,row,observation(2,b["assigned_at"]),409)
    c,h=session
    report=expect(c.get(endpoint(row,"/report")),200)
    assert report["status"]=="critical_stop"
    assert report["stop"]["reason"]=="critical_violation"
    assert report["stop"]["evidence_ref"]==body["evidence_ref"]
    assert sum(x["critical"] for x in report["arms"])==1
    assert sum(x["converted_in_window"] for x in report["arms"])==1

def test_manual_stop_and_fixed_sample_followup(session,env,variants):
    c,h=session
    row=create(session,env,variants,max_assignments=2)
    a=assign_api(session,row,1)
    b=assign_api(session,row,2)
    assign_api(session,row,3,status=409)
    r=expect(c.get(endpoint(row,"/report")),200)
    assert r["stop"]["reason"]=="sample_limit"
    observe_api(session,row,observation(1,a["assigned_at"]))
    other=create(session,env,variants)
    x=assign_api(session,other,1)
    stop=expect(c.post(endpoint(other,"/stop"),headers=h,json={"evidence_ref":"manual pause evidence"}),200)
    assert stop["reason"]=="manual"
    assert expect(c.post(endpoint(other,"/stop"),headers=h,json={"evidence_ref":"repeat"}),200)==stop
    assign_api(session,other,2,status=409)
    observe_api(session,other,observation(1,x["assigned_at"]),409)
    assert expect(c.get(endpoint(other,"/report")),200)["status"]=="stopped"

@pytest.mark.parametrize("role,read,write",[
    ("owner",200,201),("admin",200,201),("manager",200,403),("dictor",403,403),("foreign",404,404),
])
def test_rbac_org_scope(session,env,variants,role,read,write):
    row=create(session,env,variants)
    with TestClient(create_app(env[0]),base_url="https://localhost") as c:
        h=signin(c,role)
        for suffix in ("","/assignments","/report"):
            expect(c.get(endpoint(row,suffix)),read)
        expect(c.get(P+"/experiments",params={"org_id":env[1]}),read)
        assign_api((c,h),row,1,status=write)
        if write!=201:
            expect(c.post(P+"/experiments",headers=h,json={"org_id":env[1],"design":design(variants)}),write)
            expect(c.post(endpoint(row,"/stop"),headers=h,json={"evidence_ref":"test"}),write)
            observe_api((c,h),row,observation(1,int(time.time())),write)

def test_csrf_audit_no_live(session,env,variants):
    c,h=session
    row=create(session,env,variants)
    for path,body in ((P+"/experiments",{"org_id":env[1],"design":design(variants)}),
                      (endpoint(row,"/assign"),{"identity":phone(1),"stratum":"north"}),
                      (endpoint(row,"/observe"),observation(1,int(time.time()))),
                      (endpoint(row,"/stop"),{"evidence_ref":"test"})):
        expect(c.post(path,json=body),403)
    a=assign_api(session,row,1)
    body=observation(1,a["assigned_at"])
    observe_api(session,row,body)
    observe_api(session,row,body)
    expect(c.post(endpoint(row,"/stop"),headers=h,json={"evidence_ref":"test"}),200)
    with env[0].connection() as conn:
        counts=dict(conn.execute("SELECT action,count(*) FROM audit_log WHERE entity_id=? AND outcome='success' GROUP BY action",(row["id"],)).fetchall())
    for action in ("experiment_create","experiment_assign","experiment_observe","experiment_stop"):
        assert counts[action]==1
    for path in ("/originate","/esl","/start-call",endpoint(row,"/start").removeprefix(P)):
        expect(c.post(P+path,headers=h,json={}),404)
