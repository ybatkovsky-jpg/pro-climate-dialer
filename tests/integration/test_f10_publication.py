"""F10a offline publication acceptance with real F08 PCM fixtures."""
import sqlite3
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from voice_studio.app import create_app
from voice_studio.pcm_assets import PCMStore
from voice_studio import repositories as repo
from voice_studio.graph import Graph
from tests.integration.test_f07_recording import env,signin,consent,assign,upload,wav,P
from tests.integration.test_f08_pcm import wav as signal_wav
from tests.integration.test_f09_duplex import ready

def url(version):
    return P+"/versions/"+version+"/publish-offline"

def body(m):
    return {"expected_digest":m["graph_digest"],"expected_manifest_digest":m["digest"]}

@pytest.mark.parametrize("role",["owner","admin"])
def test_publish_snapshot_and_audit(env,ready,role):
    db,g,m,_=ready
    _,org,ids,profile,version=env
    with TestClient(create_app(db),base_url="https://localhost") as client:
        h=signin(client,role)
        base=P+"/recording/versions/"+version
        assert client.get(P+"/versions/"+version+"/publication").status_code==404
        assert client.post(base+"/prepare",headers=h,json={}).json()==m
        assert client.get(P+"/versions/"+version+"/publication").status_code==404
        assert client.post(url(version),json=body(m)).status_code==403
        for key in ("expected_digest","expected_manifest_digest"):
            assert client.post(url(version),headers=h,json={**body(m),key:"0"*64}).status_code==409
        r=client.post(url(version),headers=h,json=body(m))
        assert r.status_code==200,r.text
        p=r.json()
        assert p["published"] and p["offline_only"] and p["manifest"]==m
        assert p["published_by"]==ids[role] and p["published_at"]>0
        assert client.post(url(version),headers=h,json=body(m)).json()==p
        assert client.post(url(version),headers=h,json={**body(m),"expected_manifest_digest":"0"*64}).status_code==409
        assert client.get(P+"/versions/"+version+"/publication").json()==p
        assert client.get(P+"/publications",params={"org_id":org}).json()["items"][0]["version_id"]==version
        assert client.post(P+"/versions/"+version+"/approve",headers=h,json={"expected_digest":m["graph_digest"]}).status_code==409
        for path in ("/start-call","/resume","/originate"):
            assert client.post(P+path,headers=h,json={}).status_code==404
        with db.connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM offline_publications").fetchone()[0]==1
            assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='publish_offline' AND outcome='success' AND entity_id=? AND actor_id=?",(version,ids[role])).fetchone()[0]==1
            assert conn.execute("SELECT COUNT(*) FROM simulation_runs").fetchone()[0]==0
            assert conn.execute("SELECT state FROM scenario_versions WHERE id=?",(version,)).fetchone()[0]=="text_approved"
        for sql in ("UPDATE offline_publications SET published_at=0","DELETE FROM offline_publications","UPDATE scenario_versions SET graph_json='{}'"):
            with pytest.raises(sqlite3.IntegrityError):
                with db.connection(write=True) as conn:conn.execute(sql)
        with db.connection(write=True) as conn:
            data=g.model_dump()
            data["revision"]+=1
            saved=repo.update_draft(conn,ids["owner"],g.scenario_id,g.revision,Graph.model_validate(data),str(uuid4()))
            new=repo.snapshot_version(conn,ids["owner"],g.scenario_id,g.revision+1,saved["graph_digest"],str(uuid4()))
        assert client.post(url(new["id"]),headers=h,json={"expected_digest":new["graph_digest"],"expected_manifest_digest":m["digest"]}).status_code==409
        assert client.get(P+"/versions/"+version+"/publication").json()==p
        assert client.post(base+"/prepare",headers=h,json={}).json()["published"] is False
    for role,code in (("manager",403),("dictor",403),("foreign",404)):
        with TestClient(create_app(db),base_url="https://localhost") as other:
            h=signin(other,role)
            assert other.post(url(version),headers=h,json=body(m)).status_code==code
            assert other.get(P+"/versions/"+version+"/publication").status_code==code
            assert other.get(P+"/publications",params={"org_id":org}).status_code==code

@pytest.mark.parametrize("damage",["missing","changed","original_changed"])
def test_corrupt_clip_blocks_publish(env,ready,damage):
    db,g,m,_=ready
    _,org,ids,profile,version=env
    files=PCMStore(db)
    e=m["entries"][0]
    path=files.path(e["original_id"]) if damage=="original_changed" else files.pcm_path(e["pcm_id"])
    if damage=="missing":path.unlink()
    else:path.write_bytes(b"bad")
    with TestClient(create_app(db),base_url="https://localhost") as client:
        h=signin(client,"owner")
        r=client.post(url(version),headers=h,json=body(m))
        assert r.status_code==409,r.text
        assert r.json()["code"]==("missing_clip" if damage=="missing" else "changed_clip")
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM offline_publications").fetchone()[0]==0
        assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='publish_offline' AND outcome='success'").fetchone()[0]==0

@pytest.mark.parametrize("failed_qc",[False,True])
def test_incomplete_or_failed_qc(env,failed_qc):
    db,org,ids,profile,version=env
    with TestClient(create_app(db),base_url="https://localhost") as owner, TestClient(create_app(db),base_url="https://localhost") as d:
        ho=signin(owner,"owner");hd=signin(d,"dictor")
        assert consent(owner,ho,org,profile,ids["dictor"]).status_code==200
        if failed_qc:
            a=assign(owner,ho,version,ids["dictor"])
            r=upload(d,hd,a["id"],wav(.5))
            assert r.status_code==201
            p=owner.post(P+"/audio/assets/"+r.json()["id"]+"/process",headers=ho,json={})
            assert p.status_code==200 and p.json()["qc_state"]=="failed"
        m=owner.get(P+"/recording/versions/"+version+"/manifest").json()
        assert not m["ready"]
        r=owner.post(url(version),headers=ho,json=body(m))
        assert r.status_code==409 and r.json()["code"]=="missing_clip"
        assert owner.get(P+"/versions/"+version+"/publication").status_code==404
    with db.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM offline_publications").fetchone()[0]==0
