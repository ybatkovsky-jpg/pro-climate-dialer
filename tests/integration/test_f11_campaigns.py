"""F11 offline campaign API gates using real F10 publication fixtures."""
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from voice_studio.app import create_app
from voice_studio import campaigns
from tests.integration.test_f07_recording import env, signin, P
from tests.integration.test_f09_duplex import ready
from tests.integration.test_f10_simulation import published

def draft(**changes):
    return dict(name="Synthetic campaign",purpose="requested consultation",scope="ventilation",
        timezone="Asia/Vladivostok",windows=[dict(weekday=i,start_minute=0,end_minute=1440) for i in range(7)],
        max_contacts=10,max_attempts=10,max_total_seconds=600,seconds_per_contact=30,
        budget_micro_rub=10000000,planned_micro_rub_per_contact=100000,**{}) | changes

def basis(i=1,**changes):
    now=int(time.time())
    return dict(identity=f"+12025550{i:03d}",basis="explicit_consent",
        evidence_ref="synthetic evidence",granted_at=now-86400,expires_at=now+86400,
        purpose="requested consultation",scope="ventilation") | changes

def create_payload(env,published,**changes):
    _,org,_,_,_=env
    _,_,m=published
    return dict(org_id=org,version_id=m["version_id"],graph_digest=m["graph_digest"],
                manifest_digest=m["digest"],draft=draft(**changes))

def expect(response,status):
    assert response.status_code==status,response.text
    return response.json()

@pytest.fixture
def session(env,published):
    db,_,_=published
    with TestClient(create_app(db),base_url="https://localhost") as client:
        h=signin(client,"owner")
        yield client,h

def create(session,env,published,**changes):
    c,h=session
    return expect(c.post(P+"/campaigns",headers=h,json=create_payload(env,published,**changes)),201)

def endpoint(row,suffix=""):
    return P+"/campaigns/"+row["id"]+suffix

def import_rows(session,row,rows,status=200):
    c,h=session
    return expect(c.post(endpoint(row,"/contacts/import"),headers=h,json={"contacts":rows}),status)

def request(row,mode="dry_run"):
    return dict(request_key=str(uuid4()),expected_revision=row["revision"],
                expected_digest=row["draft_digest"],mode=mode)

def run(session,row,body=None,status=201):
    c,h=session
    return expect(c.post(endpoint(row,"/runs"),headers=h,json=body or request(row)),status)

def test_create_and_pin(session,env,published):
    c,h=session
    row=create(session,env,published)
    assert row["offline_only"] and row["revision"]==1
    assert row["version_id"]==published[2]["version_id"]
    assert row["manifest_digest"]==published[2]["digest"]
    assert expect(c.get(endpoint(row)),200)==row
    assert expect(c.get(P+"/campaigns",params={"org_id":row["org_id"]}),200)["items"]==[row]
    body=create_payload(env,published)
    body["manifest_digest"]="0"*64
    expect(c.post(P+"/campaigns",headers=h,json=body),409)

def test_draft_cas(session,env,published):
    c,h=session
    row=create(session,env,published)
    body=dict(expected_revision=row["revision"],expected_digest=row["draft_digest"],draft=draft(name="Revised"))
    updated=expect(c.patch(endpoint(row,"/draft"),headers=h,json=body),200)
    assert updated["revision"]==2 and updated["draft"]["name"]=="Revised"
    assert updated["draft_digest"]!=row["draft_digest"]
    expect(c.patch(endpoint(row,"/draft"),headers=h,json=body),409)
    expect(c.patch(endpoint(row,"/draft"),headers=h,json=body|{"expected_revision":2}),409)

def test_import_normalizes_and_deduplicates(session,env,published):
    c,h=session
    row=create(session,env,published)
    a=basis()
    b=a|{"identity":"+1 (202) 555-0001"}
    result=import_rows(session,row,[a,b])
    assert result["imported"]==1 and result["duplicates"]==1
    assert import_rows(session,row,[a])["duplicates"]==1
    import_rows(session,row,[a|{"evidence_ref":"conflicting evidence"}],409)
    assert expect(c.get(endpoint(row,"/contacts")),200)["items"]==[a]

def test_invalid_basis_rejects_batch(session,env,published):
    c,h=session
    row=create(session,env,published)
    bad=basis(2)
    del bad["evidence_ref"]
    import_rows(session,row,[basis(),bad],422)
    import_rows(session,row,[basis(identity="2025550001")],422)
    assert expect(c.get(endpoint(row,"/contacts")),200)["items"]==[]

def test_dry_run_idempotent_and_assignment(session,env,published):
    c,h=session
    row=create(session,env,published)
    import_rows(session,row,[basis(2),basis(1,basis="requested_contact")])
    body=request(row)
    result=run(session,row,body)
    assert result["offline_only"] and not result["live_authorized"]
    assert [x["identity"] for x in result["items"]]==[basis(1)["identity"],basis(2)["identity"]]
    assert all(x["eligible"] for x in result["items"])
    assert run(session,row,body)==result
    run(session,row,body|{"mode":"assign"},409)
    assert expect(c.get(endpoint(row,"/assignments")),200)["items"]==[]
    plan=request(row,"assign")
    assigned=run(session,row,plan)
    assert run(session,row,plan)==assigned
    assert len(expect(c.get(endpoint(row,"/assignments")),200)["items"])==2
    assert all(x["reason"]=="duplicate_assignment" for x in run(session,row)["items"])
    assert len(expect(c.get(endpoint(row,"/runs")),200)["items"])==3

@pytest.mark.parametrize("reason",["opt_out","refusal","do_not_contact"])
def test_suppression(session,env,published,reason):
    c,h=session
    row=create(session,env,published)
    contact=basis()
    import_rows(session,row,[contact])
    body=dict(org_id=row["org_id"],identity=contact["identity"],reason=reason,evidence_ref="synthetic refusal")
    old=expect(c.post(P+"/campaign-suppressions",headers=h,json=body),200)
    assert expect(c.post(P+"/campaign-suppressions",headers=h,json=body),200)==old
    assert run(session,row,request(row,"assign"))["items"]==[
        dict(identity=contact["identity"],eligible=False,reason="suppressed")]
    assert expect(c.get(endpoint(row,"/assignments")),200)["items"]==[]
    assert expect(c.get(P+"/campaign-suppressions",params={"org_id":row["org_id"]}),200)["items"]==[old]

def test_expiry_scope_and_budget(session,env,published):
    now=int(time.time())
    row=create(session,env,published,budget_micro_rub=100000)
    import_rows(session,row,[basis(1,granted_at=now-100,expires_at=now-1),
        basis(2,scope="other"),basis(3),basis(4)])
    assert [x["reason"] for x in run(session,row)["items"]]==[
        "basis_expired","basis_scope_mismatch","eligible","budget_limit"]

def test_no_live_routes(session,env,published):
    c,h=session
    row=create(session,env,published)
    for path in ("/originate","/start-call","/resume","/esl","/campaigns/"+row["id"]+"/start"):
        expect(c.post(P+path,headers=h,json={}),404)
