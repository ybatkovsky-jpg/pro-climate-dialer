"""F10b integration gates against actual F08 assets and immutable publication."""
import pytest
from fastapi.testclient import TestClient
from voice_studio.app import create_app
from voice_studio.pcm_assets import PCMStore
from tests.integration.test_f07_recording import env,signin,P
from tests.integration.test_f09_duplex import ready
from tests.integration.test_f10_publication import url,body

@pytest.fixture
def published(env,ready):
    db,g,m,_=ready
    with TestClient(create_app(db),base_url="https://localhost") as client:
        h=signin(client,"owner")
        r=client.post(url(m["version_id"]),headers=h,json=body(m))
        assert r.status_code==200,r.text
    return db,g,m

def turn(intent,text="да",**kwargs):
    return {"text":text,"intent":intent,**kwargs}

def run(client,h,m,turns,mode="text"):
    r=client.post(P+"/simulations",headers=h,json={"version_id":m["version_id"],"mode":mode,"turns":turns})
    assert r.status_code==201,r.text
    return r.json()

@pytest.mark.parametrize("mode",["text","audio"])
def test_full_dialogue_and_determinism(published,mode):
    db,g,m=published
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        script=[turn("interested"),turn("details","Вентиляция")]
        a=run(c,h,m,script,mode)
        b=run(c,h,m,script,mode)
        assert a["status"]==b["status"]=="complete",(a,b)
        assert a["id"]!=b["id"] and a["result"]==b["result"]
        r=a["result"]
        assert r["offline_only"] and r["terminal"] and r["outcome"]=="needs_review"
        assert r["manifest_digest"]==m["digest"] and r["graph_digest"]==m["graph_digest"]
        assert [x["node"] for x in r["events"]]==["hello","question","need","review"]
        assert [x["intent"] for x in r["classifications"]]==["interested","details"]
        assert r["turns_consumed"]==2 and r["frames_out"]>0
        assert r["barge_in"]==r["flushes"]==0
        entries={x["utterance_id"]:x for x in m["entries"]}
        for e in r["events"]:
            assert e["delivery"]=="delivered"
            assert e["asset"]==entries[e["utterance"]]["pcm_id"]
            assert e["sha256"]==entries[e["utterance"]]["pcm_sha256"]
        history=c.get(P+"/simulations",params={"org_id":m_org(db,m)}).json()["items"]
        assert {x["id"] for x in history}=={a["id"],b["id"]}

def m_org(db,m):
    with db.connection() as conn:
        return conn.execute("SELECT org_id FROM offline_publications WHERE version_id=?",(m["version_id"],)).fetchone()[0]

@pytest.mark.parametrize("intent,confidence,node,outcome",[
    ("unknown",1,"review","needs_review"),
    ("interested",.2,"review","needs_review"),
    ("opt_out",1,"stop","do_not_contact_requested"),
    ("refusal",1,"no","declined"),
    ("unsafe",1,"safe","unsafe"),
    ("busy",1,"busy","declined"),
])
def test_routes(published,intent,confidence,node,outcome):
    db,g,m=published
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        r=run(c,h,m,[turn(intent,confidence=confidence),turn("details")])["result"]
        assert r["terminal"] and r["outcome"]==outcome
        assert r["events"][-1]["node"]==node and r["turns_consumed"]==1

def test_audio_barge_in(published):
    db,g,m=published
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        r=run(c,h,m,[turn("interested"),turn("details",barge_in=True)],"audio")["result"]
        assert r["terminal"] and r["outcome"]=="needs_review",r
        assert r["barge_in"]==r["flushes"]==1
        assert [(x["node"],x["delivery"]) for x in r["events"]]==[
            ("hello","delivered"),("question","delivered"),("need","interrupted"),("review","delivered")]
        assert r["events"][-1]["reason"]=="fallback"

@pytest.mark.parametrize("damage",["missing","changed","failed_qc"])
def test_pinned_integrity(published,damage):
    db,g,m=published
    e=m["entries"][0]
    if damage=="failed_qc":
        # Fault injection at trusted derivative lookup, not a bypass of immutable DB triggers.
        from unittest.mock import patch
        from voice_studio import offline_recorded
        original=offline_recorded.derivative
        def damaged(conn,a):
            p=original(conn,a)
            return {**p,"qc_state":"failed"} if p and p["id"]==e["pcm_id"] else p
        with patch.object(offline_recorded,"derivative",damaged):
            with TestClient(create_app(db),base_url="https://localhost") as c:
                h=signin(c,"owner")
                r=run(c,h,m,[turn("busy")])
    else:
        path=PCMStore(db).pcm_path(e["pcm_id"])
        if damage=="missing":path.unlink()
        else:path.write_bytes(b"bad")
        with TestClient(create_app(db),base_url="https://localhost") as c:
            h=signin(c,"owner")
            r=run(c,h,m,[turn("busy")])
    assert r["status"]=="failed" and r["result"]["terminal"]
    assert r["result"]["error"]==("missing_clip" if damage=="missing" else "changed_clip")

def test_access_and_limits(env,published):
    db,g,m=published
    org=m_org(db,m)
    payload={"version_id":m["version_id"],"turns":[turn("busy")]}
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        assert c.post(P+"/simulations",json=payload).status_code==403
        assert c.post(P+"/simulations",headers=h,json={**payload,"turns":[turn("busy")]*31}).status_code==422
        r=run(c,h,m,[])
        assert r["result"]["terminal"] and r["result"]["termination"]=="script_exhausted"
        r=run(c,h,m,[turn("busy",barge_in=True)])
        assert r["status"]=="failed" and r["result"]["error"]=="audio_mode_required"
        for path in ("/start-call","/resume","/originate"):
            assert c.post(P+path,headers=h,json={}).status_code==404
    for role,code in (("manager",403),("dictor",403),("foreign",404)):
        with TestClient(create_app(db),base_url="https://localhost") as c:
            h=signin(c,role)
            assert c.post(P+"/simulations",headers=h,json=payload).status_code==code
            assert c.get(P+"/simulations",params={"org_id":org}).status_code==code

def test_unpublished_refused(env,ready):
    db,g,m,_=ready
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        assert c.post(P+"/simulations",headers=h,json={"version_id":m["version_id"],"turns":[]}).status_code==404

def test_script_mismatch(published,monkeypatch):
    from voice_studio import simulation
    from core.streaming_contracts import Recognition
    async def wrong(self,audio):
        async for _ in audio:pass
        yield Recognition("unexpected",True)
    monkeypatch.setattr(simulation.ScriptSTT,"recognize",wrong)
    db,g,m=published
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        r=run(c,h,m,[turn("busy")],"audio")
        assert r["status"]=="failed" and r["result"]["error"]=="simulation_failed"


def test_browser_russian_text_then_audio_barge_in(published):
    """Match the browser payload and reuse the authenticated API session."""
    db,g,m=published
    script=[
        turn("interested","Интересует вентиляция",confidence=1.0,barge_in=False),
        turn("details","Расскажите подробнее",confidence=1.0,barge_in=False),
    ]
    with TestClient(create_app(db),base_url="https://localhost") as c:
        h=signin(c,"owner")
        text=run(c,h,m,script,"text")
        assert text["status"]=="complete",text
        assert text["result"]["outcome"]=="needs_review"
        assert [e["node"] for e in text["result"]["events"]]==["hello","question","need","review"]
        script[1]["barge_in"]=True
        audio=run(c,h,m,script,"audio")
        assert audio["status"]=="complete",audio
        r=audio["result"]
        assert r["outcome"]=="needs_review" and r["terminal"]
        assert r["barge_in"]==r["flushes"]==1
        assert [(e["node"],e["delivery"]) for e in r["events"]]==[
            ("hello","delivered"),("question","delivered"),("need","interrupted"),("review","delivered")]
        assert r["manifest_digest"]==text["result"]["manifest_digest"]==m["digest"]
        assert {x["id"] for x in c.get(P+"/simulations",params={"org_id":m_org(db,m)}).json()["items"]}=={text["id"],audio["id"]}
