"""F13 immutable offline experience journal; synthetic evidence only."""
import sqlite3
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from voice_studio import experience as e
from voice_studio.app import create_app
from tests.integration.test_f07_recording import env,signin,P
from tests.integration.test_f12_experiments import expect

E=P+"/experience"

@pytest.fixture
def client(env):
    with TestClient(create_app(env[0]),base_url="https://localhost") as c:
        yield c,signin(c,"owner")

def event(**changes):
    return dict(source="manual_import",source_id=str(uuid4()),evidence_key="review:1",
                kind="manual_note",reason="synthetic review",segment="north",
                occurred_at=int(time.time()),evidence=[{"evidence_id":"synthetic:1"}]) | changes

def collect(client,org,events,status=201):
    c,h=client
    return expect(c.post(E+"/events",headers=h,json={
        "org_id":org,"source":"manual_import","events":events}),status)

def test_all_event_types_and_sources():
    for kind in e.KINDS:
        for source in ("manual_import","offline_simulation","experiment_observation"):
            x=e.Event.model_validate(event(kind=kind,source=source))
            assert x.kind==kind and x.source==source
    for changes in ({"kind":"invented"},{"source":"live"},{"occurred_at":-1},
                    {"version_id":str(uuid4())},{"graph_digest":"a"*64},
                    {"experiment_id":str(uuid4())},{"identity":"1234"},
                    {"evidence":[]},{"evidence":[{"evidence_id":str(i)} for i in range(17)]},
                    {"evidence":[{"evidence_id":"x"},{"evidence_id":"x"}]},
                    {"evidence":[{"evidence_id":"x","asset_id":str(uuid4())}]},
                    {"evidence":[{"evidence_id":"x","asset_digest":"a"*64}]},
                    {"evidence":[{"evidence_id":"x","start_ms":20,"end_ms":10}]},
                    {"evidence":[{"evidence_id":"x","start_ms":20}]},
                    {"evidence":[{"evidence_id":" "}]}):
        with pytest.raises(ValidationError):
            e.Event.model_validate(event(**changes))
    x=e.Event.model_validate(event(identity="+1 (202) 555-0101",version_id=str(uuid4()),
        graph_digest="a"*64,manifest_digest="b"*64,
        evidence=[{"evidence_id":str(i),"start_ms":0,"end_ms":20} for i in range(16)]))
    assert x.identity=="+12025550101" and len(x.evidence)==16

def test_invalid_api_inputs(client,env):
    org=env[1]
    for changes in ({"source":"offline_simulation"},{"kind":"other"},{"evidence":[]},
                    {"identity":"1234"},{"occurred_at":4102444800},
                    {"version_id":str(uuid4())},{"evidence":[{"evidence_id":"x","asset_id":str(uuid4()),"asset_digest":"a"*64}]}):
        collect(client,org,[event(**changes)],422)
    c,h=client
    for body in ({"org_id":org,"source":"live"},{"org_id":org,"source":"offline_simulation"},
                 {"org_id":org,"source":"experiment_observation","experiment_id":str(uuid4())}):
        expect(c.post(E+"/events",headers=h,json=body),422)

def test_idempotent_batch_conflict_and_atomicity(client,env):
    org=env[1];x=event()
    first=collect(client,org,[x,x])
    assert first["created"]==1 and first["duplicates"]==1
    assert first["items"][0]==first["items"][1]
    replay=collect(client,org,[x])
    assert replay["created"]==0 and replay["items"]==first["items"][:1]
    assert len(first["items"][0]["input_digest"])==64
    collect(client,org,[event(),x|{"reason":"changed"}],409)
    c,_=client
    rows=expect(c.get(E+"/events",params={"org_id":org}),200)["items"]
    assert rows==first["items"][:1]
    with env[0].connection() as conn:
        assert conn.execute("SELECT count(*) FROM audit_log WHERE action='experience_insert' AND entity_id=?",
                            (rows[0]["id"],)).fetchone()[0]==1

def test_immutable_journal(client,env):
    collect(client,env[1],[event()])
    for sql in ("UPDATE offline_experience_events SET reason='rewritten'",
                "DELETE FROM offline_experience_events"):
        with pytest.raises(sqlite3.IntegrityError):
            with env[0].connection(write=True) as conn:
                conn.execute(sql)

def test_roles_and_org_scope(env):
    db,org,*_=env
    for role,read,write in (("owner",200,201),("admin",200,201),("manager",200,403),
                            ("dictor",403,403),("foreign",404,404)):
        with TestClient(create_app(db),base_url="https://localhost") as c:
            h=signin(c,role)
            for path in ("/events","/analytics"):
                expect(c.get(E+path,params={"org_id":org}),read)
            collect((c,h),org,[event()],write)
            expect(c.post(E+"/sample",headers=h,json={"org_id":org,"seed":"role","limit":1}),
                   200 if write==201 else write)

def test_csrf_and_no_live(client,env):
    c,h=client;org=env[1]
    expect(c.post(E+"/events",json={"org_id":org,"source":"manual_import","events":[event()]}),403)
    expect(c.post(E+"/sample",json={"org_id":org,"seed":"x","limit":1}),403)
    for path in ("/originate","/esl","/start-call","/experience/start-call","/experience/live"):
        expect(c.post(P+path,headers=h,json={}),404)

def test_filters_pagination_and_sampling(client,env):
    c,h=client;org=env[1];now=int(time.time())
    rows=[event(kind="unknown_question" if i<6 else "refusal",segment="north" if i<6 else "south",
                occurred_at=now-i) for i in range(10)]
    collect(client,org,rows)
    params={"org_id":org,"kind":"unknown_question","segment":"north","from_at":now-3,"to_at":now}
    page=expect(c.get(E+"/events",params=params|{"limit":2}),200)
    second=expect(c.get(E+"/events",params=params|{"limit":2,"offset":2}),200)
    assert len(page["items"])==len(second["items"])==2
    assert not {x["id"] for x in page["items"]}&{x["id"] for x in second["items"]}
    req={"org_id":org,"seed":"fixed","limit":5}
    a=expect(c.post(E+"/sample",headers=h,json=req),200)
    b=expect(c.post(E+"/sample",headers=h,json=req),200)
    assert a==b and a["size"]==5 and a["population"]==10
    assert a["seed"]=="fixed" and len(a["digest"])==len(a["population_digest"])==64
    assert sum(x["kind"]=="unknown_question" for x in a["items"])==3
    assert len(expect(c.get(E+"/events",params={"org_id":org}),200)["items"])==10
    for changes in ({"limit":0},{"limit":201},{"seed":""}):
        expect(c.post(E+"/sample",headers=h,json=req|changes),422)
    report=expect(c.get(E+"/analytics",params=params),200)
    assert report["event_count"]==4 and report["groups"]["kind"]=={"unknown_question":4}
    assert report["denominators"]["experiment_assigned"]==0
