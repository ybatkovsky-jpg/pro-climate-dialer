"""Offline F08 API, migration, immutable derivatives and crash recovery."""
import sqlite3
from hashlib import sha256
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.integration.test_f07_recording import env, signin, consent, assign, upload, wav, P
from tests.integration.test_f08_pcm import wav as signal_wav
from voice_studio.app import create_app
from voice_studio.pcm_assets import PCMStore
from voice_studio.storage import StudioDB, MIGRATIONS

def setup_assets(env, owner, dictor, raw):
    db,org,ids,profile,version=env
    ho=signin(owner,"owner")
    hd=signin(dictor,"dictor")
    assert consent(owner,ho,org,profile,ids["dictor"]).status_code==200
    a=assign(owner,ho,version,ids["dictor"])
    r=upload(dictor,hd,a["id"],raw)
    assert r.status_code==201,r.text
    return ho,hd,r.json()

def test_v6_v7(tmp_path):
    root=tmp_path/"studio";root.mkdir(mode=0o700)
    protected=(tmp_path/"middleware.db",tmp_path/"staging.db")
    old=StudioDB(root/"state.db",protected=protected,migrations=MIGRATIONS[:6])
    old.initialize()
    new=StudioDB(old.path,protected=protected,migrations=MIGRATIONS[:7])
    new.initialize();new.initialize()
    with new.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0]==7
        assert conn.execute("SELECT COUNT(*) FROM pcm_derivatives").fetchone()[0]==0
    assert len(list(root.glob("*.backup")))==1

def test_v7_v8(tmp_path):
    root=tmp_path/"studio";root.mkdir(mode=0o700)
    protected=(tmp_path/"middleware.db",tmp_path/"staging.db")
    old=StudioDB(root/"state.db",protected=protected,migrations=MIGRATIONS[:7])
    old.initialize()
    from voice_studio.operator import bootstrap
    org,user=bootstrap(old,"Migration fixture","owner","synthetic-password")
    new=StudioDB(old.path,protected=protected)
    new.initialize();new.initialize()
    with new.connection() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0]==len(MIGRATIONS)
        assert len(MIGRATIONS)>=8
        assert conn.execute("SELECT id FROM users").fetchone()[0]==user
        assert conn.execute("SELECT id FROM organizations").fetchone()[0]==org
        assert conn.execute("SELECT COUNT(*) FROM pcm_derivatives").fetchone()[0]==0
        assert conn.execute("SELECT COUNT(*) FROM offline_publications").fetchone()[0]==0
    assert len(list(root.glob("*.backup")))==1

@pytest.mark.parametrize("good",[True,False])
def test_process_and_integrity(env,good):
    db,org,ids,profile,version=env
    raw=signal_wav() if good else wav(.5)
    with TestClient(create_app(db),base_url="https://localhost") as owner, TestClient(create_app(db),base_url="https://localhost") as d:
        ho,hd,a=setup_assets(env,owner,d,raw)
        url=P+"/audio/assets/"+a["id"]
        assert owner.post(url+"/process",json={}).status_code==403
        assert d.post(url+"/process",headers=hd,json={}).status_code==403
        r=owner.post(url+"/process",headers=ho,json={})
        assert r.status_code==200,r.text
        p=r.json()
        assert p["id"]!=a["id"] and p["original_id"]==a["id"]
        assert p["qc_state"]==("passed" if good else "failed")
        if not good:
            assert "silence" in p["qc"]["reasons"]
        raw_pcm=owner.get(url+"/pcm")
        assert raw_pcm.status_code==200
        assert sha256(raw_pcm.content).hexdigest()==p["sha256"]
        assert len(raw_pcm.content)==p["size"]==p["duration_ms"]*16
        assert owner.get(url+"/original").content==raw
        assert owner.post(url+"/process",headers=ho,json={}).json()==p
        assert owner.get(url+"/processing").json()["pcm"]==p
        with pytest.raises(sqlite3.IntegrityError):
            with db.connection(write=True) as conn:
                conn.execute("UPDATE pcm_derivatives SET size=2 WHERE id=?",(p["id"],))
        with pytest.raises(sqlite3.IntegrityError):
            with db.connection(write=True) as conn:
                conn.execute("DELETE FROM pcm_derivatives WHERE id=?",(p["id"],))
        for login,status in [("second",404),("foreign",404),("manager",403)]:
            with TestClient(create_app(db),base_url="https://localhost") as other:
                h=signin(other,login)
                assert other.get(url+"/pcm").status_code==status
                assert other.post(url+"/process",headers=h,json={}).status_code==status
        files=PCMStore(db)
        path=files.pcm_path(p["id"])
        path.write_bytes(b"bad")
        r=owner.get(url+"/pcm")
        assert r.status_code==409 and r.json()["code"]=="changed_clip"
        path.unlink()
        r=owner.get(url+"/pcm")
        assert r.status_code==409 and r.json()["code"]=="missing_clip"

def test_recovery(env):
    db,*_=env
    files=PCMStore(db)
    orphan=str(uuid4());temp=str(uuid4())
    files.write_pcm(orphan,b"ab")
    path=files.pcm_path(temp,suffix=".pcm.tmp")
    from core.private_storage import private_fd
    import os
    with os.fdopen(private_fd(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL),"wb") as f:
        f.write(b"partial")
    with TestClient(create_app(db),base_url="https://localhost"):
        assert not path.exists()
        assert not files.pcm_path(orphan).exists()
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM pcm_derivatives").fetchone()[0]==0

def test_manifest_full_coverage_and_no_publish(env):
    db,org,ids,profile,version=env
    base=P+"/recording/versions/"+version
    with TestClient(create_app(db),base_url="https://localhost") as owner, TestClient(create_app(db),base_url="https://localhost") as d:
        ho=signin(owner,"owner");hd=signin(d,"dictor")
        assert consent(owner,ho,org,profile,ids["dictor"]).status_code==200
        before=owner.get(base+"/manifest").json()
        assert not before["ready"] and not before["published"]
        assert before["errors"] and all(e["code"]=="missing_clip" for e in before["errors"])
        utterances=owner.get(base+"/utterances").json()["items"]
        assert utterances
        for u in utterances:
            a=assign(owner,ho,version,ids["dictor"],u["id"])
            original=upload(d,hd,a["id"],signal_wav())
            assert original.status_code==201,original.text
            asset=original.json()
            r=owner.post(P+"/audio/assets/"+asset["id"]+"/process",headers=ho,json={})
            assert r.status_code==200,r.text
            assert r.json()["qc_state"]=="passed"
            listing=owner.get(base+"/audio",params={"utterance_id":u["id"]})
            assert listing.status_code==200 and listing.json()["items"][0]["pcm"]["id"]==r.json()["id"]
        assert owner.post(base+"/prepare",json={}).status_code==403
        assert d.post(base+"/prepare",headers=hd,json={}).status_code==403
        r=owner.post(base+"/prepare",headers=ho,json={})
        assert r.status_code==200,r.text
        m=r.json()
        assert m["ready"] and not m["published"] and not m["errors"]
        assert m["voice_profile_id"]==profile and len(m["entries"])==len(utterances)
        assert len(m["digest"])==64 and owner.get(base+"/manifest").json()==m
        with db.connection() as conn:
            assert conn.execute("SELECT state FROM scenario_versions WHERE id=?",(version,)).fetchone()[0]=="text_approved"
        path=PCMStore(db).path(m["entries"][0]["original_id"])
        path.write_bytes(b"changed")
        broken=owner.get(base+"/manifest").json()
        assert not broken["ready"] and any(e["code"]=="changed_clip" for e in broken["errors"])
        path.unlink()
        missing=owner.get(base+"/manifest").json()
        assert not missing["ready"] and any(e["code"]=="missing_clip" for e in missing["errors"])
