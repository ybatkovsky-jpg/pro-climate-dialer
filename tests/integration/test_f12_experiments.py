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
