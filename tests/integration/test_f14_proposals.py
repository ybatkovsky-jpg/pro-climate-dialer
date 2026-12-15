"""F14 manually reviewed offline improvements: immutable evidence and versions."""
import sqlite3
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from voice_studio import proposals as p, repositories as repo
from voice_studio.app import create_app
from voice_studio.graph import Graph, graph_digest
from tests.integration.test_f07_recording import env,signin,P
from tests.integration.test_f12_experiments import expect
from tests.integration.test_f13_experience import event,collect
from tests.integration.test_f09_duplex import ready
from tests.integration.test_f10_simulation import published

U=P+"/proposals"

@pytest.fixture
def client(env):
    # Login inside the test AFTER all dependent fixtures have completed.
    with TestClient(create_app(env[0]),base_url="https://localhost") as c:
        yield c

def approved_base(env):
    db,org,ids,_,vid=env
    with db.connection() as conn:
        v=repo.scoped_version(conn,ids["owner"],vid)
        return repo.verify_version(conn,v)

def text_change(g):
    u=g.utterances[0]
    return {"action":"change","entity":"text","key":u.id,
            "value":u.model_dump(mode="json")|{"text":u.text+" Уточним ваш вопрос."}}

def body(g,vid,ids,**changes):
    return dict(base_version_id=vid,base_graph_digest=graph_digest(g),evidence_ids=ids,
        segment="north",metric_kind="unknown_question",to_at=int(time.time()),
        title="Synthetic improvement",problem="Unknown question",hypothesis="Clarify request",
        alternatives=["Clarify","Keep current"],diff=[text_change(g)],
        test_plan={"simulations":["Unknown question","Opt-out"],"experiment":"Offline comparison",
                   "success_metric":"Review evidence","stop_rule":"Stop on safety violation"})|changes

def manual_fixture(client,env):
    h=signin(client,"owner")
    g=approved_base(env)
    ev=collect((client,h),env[1],[event(kind="unknown_question")])["items"][0]
    return h,g,body(g,env[4],[ev["id"]]),ev

def create(c,h,org,b,status=201):
    return expect(c.post(U,headers=h,json={"org_id":org,"proposal":b}),status)

def submit(c,h,x,status=200,**changes):
    return expect(c.post(U+"/"+x["id"]+"/submit",headers=h,json={
        "expected_revision":x["revision"],"expected_digest":x["digest"]}|changes),status)

def decide(c,h,x,action="approve",status=200,**changes):
    return expect(c.post(U+"/"+x["id"]+"/"+action,headers=h,json={
        "expected_digest":x["digest"]}|changes),status)

def edit(c,h,x,b,status=200,**changes):
    return expect(c.patch(U+"/"+x["id"]+"/draft",headers=h,json={
        "expected_revision":x["revision"],"expected_digest":x["digest"],"proposal":b}|changes),status)

def test_draft_evidence_snapshot_and_counts(client,env):
    h,g,b,ev=manual_fixture(client,env)
    x=create(client,h,env[1],b)
    assert x["status"]=="draft" and x["revision"]==1 and x["offline_only"]
    assert x["result_version_id"] is None and not x["base_published"]
    assert x["evidence"][0]["id"]==ev["id"]
    for k in ("occurred_at","evidence","input_digest","segment","version_id","graph_digest","manifest_digest"):
        assert x["evidence"][0][k]==ev[k]
    d=x["denominator"]
    assert d["selected_events"]==1 and d["basis"]=="selected_evidence_counts_only"
    assert d["experiment_assigned"] is None and d["experiment_answered"] is None
    assert d["rate_assigned"] is None and d["rate_answered"] is None
    assert len(x["new_clips"])==1 and x["new_clips"][0]["reason"]=="changed"
    assert expect(client.get(U+"/"+x["id"]),200)==x
    assert expect(client.get(U,params={"org_id":env[1],"status":"draft"}),200)["items"]==[x]

def test_invalid_evidence_and_shape(client,env):
    h,g,b,ev=manual_fixture(client,env)
    for changes in ({"evidence_ids":[]},{"evidence_ids":[ev["id"],ev["id"]]},
                    {"alternatives":["one"]},{"alternatives":["same","same"]},{"diff":[]},
                    {"segment":"south"},{"metric_kind":"refusal"},
                    {"from_at":ev["occurred_at"]+1},{"to_at":ev["occurred_at"]-1},
                    {"denominator":{"experiment_assigned":999}}):
        create(client,h,env[1],b|changes,422)
    create(client,h,env[1],b|{"evidence_ids":[str(uuid4())]},404)
    create(client,h,env[1],b|{"base_graph_digest":"0"*64},409)
    create(client,h,env[1],b|{"base_manifest_digest":"0"*64},409)

def test_invalid_diff_operations(client,env):
    h,g,b,_=manual_fixture(client,env)
    op=b["diff"][0]
    for diff in ([op,op],[op|{"action":"bogus"}],[op|{"key":"wrong"}],
                 [op|{"action":"add"}],[op|{"value":None}],
                 [{"action":"remove","entity":"text","key":op["key"]}],
                 [{"action":"remove","entity":"node","key":g.entry}],
                 [{"action":"add","entity":"route","key":"price","node_id":"absent",
                   "value":{"intent":"price","target":g.entry}}],
                 [{"action":"add","entity":"capture","key":"test","value":{"field":"test","type":"text"}}]):
        create(client,h,env[1],b|{"diff":diff},422)

def test_revision_digest_cas_and_submit_freeze(client,env):
    h,g,b,_=manual_fixture(client,env)
    x=create(client,h,env[1],b)
    edit(client,h,x,b|{"title":"Revised"},409,expected_digest="0"*64)
    edit(client,h,x,b|{"title":"Revised"},409,expected_revision=2)
    y=edit(client,h,x,b|{"title":"Revised"})
    assert y["revision"]==2 and y["digest"]!=x["digest"]
    submit(client,h,x,409)
    submit(client,h,y,409,expected_digest="0"*64)
    s=submit(client,h,y)
    assert s["status"]=="submitted" and s["digest"]==y["digest"]
    assert s["evidence"]==y["evidence"] and s["denominator"]==y["denominator"]
    assert submit(client,h,y)==s
    edit(client,h,s,b,409)
    for sql in ("UPDATE improvement_proposals SET payload_json='{}'",
                "DELETE FROM improvement_proposals"):
        with pytest.raises(sqlite3.IntegrityError):
            with env[0].connection(write=True) as conn:conn.execute(sql)

def test_approve_new_unapproved_version_and_replay(client,env):
    h,g,b,_=manual_fixture(client,env)
    x=submit(client,h,create(client,h,env[1],b))
    with env[0].connection() as conn:
        before=dict(repo.scoped_version(conn,env[2]["owner"],env[4]))
        count=conn.execute("SELECT count(*) FROM scenario_versions").fetchone()[0]
    y=decide(client,h,x)
    assert y["status"]=="approved" and y["result_version_id"]!=env[4]
    assert decide(client,h,x)==y
    with env[0].connection() as conn:
        assert dict(repo.scoped_version(conn,env[2]["owner"],env[4]))==before
        v=repo.scoped_version(conn,env[2]["owner"],y["result_version_id"])
        assert v["state"]=="draft" and v["graph_digest"]==x["candidate_graph_digest"]
        assert v["draft_revision"]==g.revision+1
        assert conn.execute("SELECT count(*) FROM scenario_versions").fetchone()[0]==count+1
        assert conn.execute("SELECT count(*) FROM offline_publications").fetchone()[0]==0
        assert conn.execute("SELECT count(*) FROM audit_log WHERE entity_id=? AND action='proposal_approve'",(x["id"],)).fetchone()[0]==1
    # A draft snapshot is not an eligible base.
    candidate=p.apply_diff(g,p.Proposal.model_validate(b).diff)
    create(client,h,env[1],body(candidate,y["result_version_id"],b["evidence_ids"]),409)

def test_reject_terminal_and_audit(client,env):
    h,g,b,_=manual_fixture(client,env)
    x=submit(client,h,create(client,h,env[1],b))
    y=decide(client,h,x,"reject",reason="Insufficient evidence")
    assert y["status"]=="rejected" and y["decision_reason"]=="Insufficient evidence"
    assert y["result_version_id"] is None
    assert decide(client,h,x,"reject",reason="Insufficient evidence")==y
    decide(client,h,x,"reject",409,reason="Different reason")
    decide(client,h,x,status=409)
    edit(client,h,y,b,409)
    with env[0].connection() as conn:
        counts=dict(conn.execute("SELECT action,count(*) FROM audit_log WHERE entity_id=? GROUP BY action",(x["id"],)))
        assert counts["proposal_create"]==counts["proposal_submit"]==counts["proposal_reject"]==1

def test_concurrent_base_edit_rejected(client,env):
    h,g,b,_=manual_fixture(client,env)
    x=submit(client,h,create(client,h,env[1],b))
    candidate=p.apply_diff(g,p.Proposal.model_validate(b).diff)
    with env[0].connection(write=True) as conn:
        repo.update_draft(conn,env[2]["owner"],g.scenario_id,g.revision,candidate,str(uuid4()))
    decide(client,h,x,status=409)
    assert expect(client.get(U+"/"+x["id"]),200)["status"]=="submitted"

def test_rbac_csrf_org_scope_and_no_live(client,env):
    h,g,b,_=manual_fixture(client,env)
    x=submit(client,h,create(client,h,env[1],b))
    for role,read,decision in (("manager",200,403),("dictor",403,403),("foreign",404,404),("admin",200,200)):
        with TestClient(create_app(env[0]),base_url="https://localhost") as c:
            headers=signin(c,role)
            expect(c.get(U+"/"+x["id"]),read)
            expect(c.get(U+"/bases",params={"org_id":env[1]}),read)
            decide(c,headers,x,status=decision)
    expect(client.post(U,json={"org_id":env[1],"proposal":b}),403)
    expect(client.patch(U+"/"+x["id"]+"/draft",json={"expected_revision":1,"expected_digest":x["digest"],"proposal":b}),403)
    for action,payload in (("submit",{"expected_revision":1,"expected_digest":x["digest"]}),
                           ("approve",{"expected_digest":x["digest"]}),
                           ("reject",{"expected_digest":x["digest"],"reason":"test"})):
        expect(client.post(U+"/"+x["id"]+"/"+action,json=payload),403)
    for path in ("/originate","/esl","/start-call","/proposals/live-only/start"):
        expect(client.post(P+path,headers=h,json={}),404)
    # The GET /proposals/{pid} pattern matches this path, but POST is forbidden.
    expect(client.post(P+"/proposals/live",headers=h,json={}),405)

def test_published_base_preserved_new_clips_required(client,env,published):
    h=signin(client,"owner")
    db,g,m=published
    ev=collect((client,h),env[1],[event(kind="unknown_question",version_id=m["version_id"],
        graph_digest=m["graph_digest"],manifest_digest=m["digest"])])["items"][0]
    b=body(g,m["version_id"],[ev["id"]],base_manifest_digest=m["digest"])
    x=submit(client,h,create(client,h,env[1],b))
    assert x["base_published"] and x["evidence"][0]["manifest_digest"]==m["digest"]
    with db.connection() as conn:
        original=dict(conn.execute("SELECT * FROM offline_publications WHERE version_id=?",(m["version_id"],)).fetchone())
        original_version=dict(repo.scoped_version(conn,env[2]["owner"],m["version_id"]))
    y=decide(client,h,x)
    vid=y["result_version_id"]
    assert x["new_clips"][0]["reason"]=="changed"
    with db.connection() as conn:
        assert dict(conn.execute("SELECT * FROM offline_publications WHERE version_id=?",(m["version_id"],)).fetchone())==original
        assert dict(repo.scoped_version(conn,env[2]["owner"],m["version_id"]))==original_version
        assert repo.scoped_version(conn,env[2]["owner"],vid)["state"]=="draft"
        assert conn.execute("SELECT count(*) FROM offline_publications").fetchone()[0]==1
    expect(client.post(P+"/versions/"+vid+"/publish-offline",headers=h,json={
        "expected_digest":x["candidate_graph_digest"],"expected_manifest_digest":m["digest"]}),409)
    expect(client.post(P+"/versions/"+vid+"/approve",headers=h,json={"expected_digest":x["candidate_graph_digest"]}),200)
    manifest=expect(client.post(P+"/recording/versions/"+vid+"/prepare",headers=h,json={}),200)
    assert not manifest["ready"]
