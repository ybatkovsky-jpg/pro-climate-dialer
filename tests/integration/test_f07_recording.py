"""F07 original recording admission, consent, isolation, integrity; synthetic audio only."""
import asyncio
from datetime import date, timedelta
from hashlib import sha256
import io
import json
import os
import sqlite3
import struct
import time
import wave
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from voice_studio.app import create_app
from voice_studio.auth import CSRF_COOKIE
from voice_studio.audio_formats import inspect_audio, InvalidAudio, MAX_BYTES
from voice_studio.generation import Brief, MockProvider
from voice_studio.graph import Graph
from voice_studio.operator import bootstrap, password_hash
from voice_studio.recording import OriginalStore
from voice_studio.storage import StudioDB, MIGRATIONS
from voice_studio import repositories as repo

P="/studio/api/v1"
PW="synthetic-password"


def wav(seconds=.25,rate=8000,channels=1,width=2):
    out=io.BytesIO()
    with wave.open(out,"wb") as w:
        w.setnchannels(channels);w.setsampwidth(width);w.setframerate(rate)
        w.writeframes(b"\x00"*(int(seconds*rate)*channels*width))
    return out.getvalue()


def ebml(ident,payload):
    i=ident.to_bytes((ident.bit_length()+7)//8,"big")
    for n in range(1,9):
        if len(payload)<(1<<(7*n))-1:
            return i+(len(payload)|(1<<(7*n))).to_bytes(n,"big")+payload
    raise AssertionError("test element too large")


def webm(*,codec=b"A_OPUS",packet=b"\xf8\xff\xfe",stamp=0,flags=0):
    # Synthetic container framing only. Real codec output is tested in Chromium.
    head=b"OpusHead"+bytes([1,1])+struct.pack("<HIhB",312,48000,0,0)
    header=ebml(0x1A45DFA3,ebml(0x4282,b"webm"))
    track=ebml(0xAE,ebml(0xD7,b"\x01")+ebml(0x83,b"\x02")+ebml(0x86,codec)+ebml(0x63A2,head))
    cluster=ebml(0x1F43B675,ebml(0xE7,stamp.to_bytes(4,"big"))+ebml(0xA3,b"\x81\x00\x00"+bytes([flags])+packet))
    return header+ebml(0x18538067,ebml(0x1654AE6B,track)+cluster)


@pytest.fixture
def env(tmp_path,monkeypatch):
    monkeypatch.setenv("STUDIO_GENERATION_PROVIDER","mock")
    monkeypatch.setenv("STUDIO_ALLOW_EXTERNAL_GENERATION","0")
    root=tmp_path/"studio";root.mkdir(mode=0o700)
    db=StudioDB(root/"state.db",protected=(tmp_path/"middleware.db",tmp_path/"staging.db"))
    db.initialize()
    org,owner=bootstrap(db,"Synthetic company","owner",PW)
    ids={"owner":owner}
    other=str(uuid4())
    encoded=password_hash(PW)
    with db.connection(write=True) as conn:
        conn.execute("INSERT INTO organizations VALUES(?,?)",(other,"Other"))
        for login,oid,role in [("dictor",org,"dictor"),("second",org,"dictor"),("manager",org,"manager"),
                               ("admin",org,"admin"),("foreign",other,"owner")]:
            uid=str(uuid4());ids[login]=uid
            conn.execute("INSERT INTO users VALUES(?,?,?,1)",(uid,login,encoded))
            conn.execute("INSERT INTO memberships VALUES(?,?,?,1)",(oid,uid,role))
        profile=repo.create_voice_profile(conn,owner,org,"Synthetic profile",str(uuid4()))
        draft=repo.create_scenario(conn,owner,org,"Synthetic script",str(uuid4()))
        base=Graph.model_validate(draft["graph"])
        result=json.loads(asyncio.run(MockProvider().generate(Brief(goal="Test",product="Test",tone="business"),base,profile["id"])))
        g=Graph.model_validate(result["graph"])
        saved=repo.update_draft(conn,owner,draft["id"],1,g,str(uuid4()))
        v=repo.snapshot_version(conn,owner,draft["id"],2,saved["graph_digest"],str(uuid4()))
        repo.approve_version(conn,owner,v["id"],v["graph_digest"],str(uuid4()))
    return db,org,ids,profile["id"],v["id"]


def signin(client,login):
    assert client.post(P+"/auth/login",json={"login":login,"password":PW}).status_code==200
    return {"x-csrf-token":client.cookies.get(CSRF_COOKIE)}


def consent(client,h,org,profile,dictor,**changes):
    body={"dictor_id":dictor,"expected_version":1,"reference":"Synthetic document #1",
          "signed_on":date.today().isoformat(),"expires_on":(date.today()+timedelta(days=30)).isoformat(),
          "confirmed":True,**changes}
    return client.post(P+"/recording/profiles/"+profile+"/consent",params={"org_id":org},headers=h,json=body)


def assign(client,h,version,dictor,utterance="hello"):
    r=client.post(P+"/recording/assignments",headers=h,
                  json={"version_id":version,"utterance_id":utterance,"dictor_id":dictor})
    assert r.status_code==201,r.text
    return r.json()


def upload(client,h,aid,data,key=None,mime="application/octet-stream"):
    return client.post(P+"/audio/assets",params={"assignment_id":aid,"idempotency_key":key or str(uuid4())},
                       headers={**h,"content-type":mime},content=data)


def test_formats_valid():
    assert inspect_audio(wav())==("audio/wav",250)
    assert inspect_audio(webm())==("audio/webm",20)


@pytest.mark.parametrize("data",[
    b"",b"RIFF"+b"\x00"*100,b"\x1a\x45\xdf\xa3"+b"\x00"*50,
    wav(width=1),wav(channels=3),wav(rate=4000),wav(seconds=60.1),
    wav()[:-1],wav()+b"junk",webm(codec=b"A_VORBIS"),webm(flags=2),
    webm(packet=b"\xfb\x00"),webm()[:-1],b"ID3"+b"\x00"*200,
],ids=["empty","fake-riff","fake-ebml","pcm8","three-channels","low-rate","long-wav",
       "truncated-wav","trailing-wav","wrong-codec","laced-webm","bad-opus","truncated-webm","mp3"])
def test_malformed_audio(data):
    with pytest.raises(InvalidAudio):
        inspect_audio(data)


def test_assigned_dictor_upload_consent_replay_and_original_integrity(env):
    db,org,ids,profile,version=env
    with TestClient(create_app(db),base_url="https://localhost") as owner, TestClient(create_app(db),base_url="https://localhost") as d:
        ho=signin(owner,"owner");hd=signin(d,"dictor")
        a=assign(owner,ho,version,ids["dictor"])
        assert not a["can_record"]
        assert upload(d,hd,a["id"],wav()).status_code==403
        assert consent(d,hd,org,profile,ids["dictor"]).status_code==403
        assert consent(owner,ho,org,profile,ids["dictor"],confirmed=False).status_code==422
        assert consent(owner,ho,org,profile,ids["dictor"],reference=" ").status_code==422
        c=consent(owner,ho,org,profile,ids["dictor"])
        assert c.status_code==200,c.text
        assert c.json()["status"]=="active"
        queue=d.get(P+"/recording/assignments",params={"org_id":org}).json()["items"]
        assert len(queue)==1 and queue[0]["can_record"] and "reference" not in queue[0]["consent"]
        assert upload(d,{},a["id"],wav()).status_code==403
        assert upload(d,hd,a["id"],b"<html>not audio</html>",mime="audio/wav").status_code==422
        assert upload(d,hd,a["id"],b"x"*(MAX_BYTES+1)).status_code==413
        raw=wav();key=str(uuid4())
        # Declared MIME intentionally wrong: actual container determines format.
        r=upload(d,hd,a["id"],raw,key,mime="audio/webm")
        assert r.status_code==201,r.text
        asset=r.json()
        assert asset["media_type"]=="audio/wav" and asset["duration_ms"]==250
        assert asset["original_sha256"]==sha256(raw).hexdigest()
        assert asset["original_size"]==len(raw) and asset["qc_state"]=="pending"
        assert "storage_key" not in asset
        assert upload(d,hd,a["id"],raw,key).json()==asset
        assert upload(d,hd,a["id"],wav(.5),key).status_code==409
        second=upload(d,hd,a["id"],webm())
        assert second.status_code==201,second.text
        assert second.json()["id"]!=asset["id"]
        assert d.get(P+"/audio/assets",params={"assignment_id":a["id"]}).json()["items"][0]["id"] in {asset["id"],second.json()["id"]}
        url=P+"/audio/assets/"+asset["id"]
        assert d.get(url).json()==asset
        original=owner.get(url+"/original")
        assert original.status_code==200 and original.content==raw
        assert original.headers["content-type"]=="audio/wav"
        assert original.headers["cache-control"]=="no-store"
        path=OriginalStore(db).path(asset["id"])
        if os.name=="posix":
            assert path.stat().st_mode&0o777==0o600 and path.parent.stat().st_mode&0o777==0o700
        assert path.read_bytes()==raw
        with db.connection() as conn:
            assert conn.execute("SELECT COUNT(*) FROM recording_originals").fetchone()[0]==2
            assert conn.execute("SELECT COUNT(*) FROM audio_assets WHERE pcm_sha256 IS NOT NULL").fetchone()[0]==0
        with pytest.raises(sqlite3.IntegrityError):
            with db.connection(write=True) as conn:
                conn.execute("UPDATE audio_assets SET original_size=1 WHERE id=?",(asset["id"],))
        with TestClient(create_app(db),base_url="https://localhost") as again:
            signin(again,"admin")
            assert again.get(url+"/original").content==raw
        path.write_bytes(b"corrupted")
        assert owner.get(url+"/original").status_code==503
        path.unlink()
        assert owner.get(url+"/original").status_code==503


def test_scoped_queue_and_consent_revocation(env):
    db,org,ids,profile,version=env
    with TestClient(create_app(db),base_url="https://localhost") as owner, TestClient(create_app(db),base_url="https://localhost") as d:
        ho=signin(owner,"owner");hd=signin(d,"dictor")
        a=assign(owner,ho,version,ids["dictor"])
        other=assign(owner,ho,version,ids["second"],"question")
        assert consent(owner,ho,org,profile,ids["dictor"]).status_code==200
        assert consent(owner,ho,org,profile,ids["dictor"]).status_code==409
        assert upload(d,hd,other["id"],wav()).status_code==404
        assert upload(owner,ho,a["id"],wav()).status_code==404
        r=upload(d,hd,a["id"],wav());assert r.status_code==201,r.text
        asset=r.json();url=P+"/audio/assets/"+asset["id"]
        assert d.get(P+"/recording/assignments",params={"org_id":org}).json()["items"][0]["id"]==a["id"]
        for login,status in [("second",404),("foreign",404),("manager",403)]:
            with TestClient(create_app(db),base_url="https://localhost") as b:
                hb=signin(b,login)
                assert b.get(url).status_code==status
                assert b.get(url+"/original").status_code==status
                assert b.get(P+"/audio/assets",params={"assignment_id":a["id"]}).status_code==status
                assert upload(b,hb,a["id"],wav()).status_code==status
        assert owner.post(P+"/recording/profiles/"+profile+"/revoke",params={"org_id":org},
                          headers=ho,json={"expected_version":2}).status_code==200
        assert upload(d,hd,a["id"],wav()).status_code==403
        assert owner.get(url+"/original").status_code==200  # retained evidence, not live use
        assert d.get(P+"/recording/assignments",params={"org_id":org}).json()["items"][0]["consent"]["status"]=="revoked"


def test_quota_and_rate_limit(env,monkeypatch):
    db,org,ids,profile,version=env
    with TestClient(create_app(db),base_url="https://localhost") as owner, TestClient(create_app(db),base_url="https://localhost") as d:
        ho=signin(owner,"owner");hd=signin(d,"dictor")
        a=assign(owner,ho,version,ids["dictor"])
        assert consent(owner,ho,org,profile,ids["dictor"]).status_code==200
        monkeypatch.setattr("voice_studio.recording.MAX_STORE_BYTES",1)
        assert upload(d,hd,a["id"],wav()).status_code==429
        with db.connection(write=True) as conn:
            assert conn.execute("SELECT COUNT(*) FROM recording_originals").fetchone()[0]==0
            conn.execute("INSERT OR REPLACE INTO rate_limits VALUES(?,?,?)",
                         ("user:"+ids["dictor"],int(time.time()),60))
        assert upload(d,hd,a["id"],wav()).status_code==429


def test_migration_v5_to_v6(tmp_path):
    root=tmp_path/"studio";root.mkdir(mode=0o700)
    protected=(tmp_path/"middleware.db",tmp_path/"staging.db")
    old=StudioDB(root/"state.db",protected=protected,migrations=MIGRATIONS[:5]);old.initialize()
    org,owner=bootstrap(old,"Synthetic","owner",PW)
    with old.connection(write=True) as conn:
        draft=repo.create_scenario(conn,owner,org,"Preserved",str(uuid4()))
    new=StudioDB(old.path,protected=protected,migrations=MIGRATIONS[:6]);new.initialize();new.initialize()
    with new.connection() as conn:
        assert repo.draft_result(repo.scoped_scenario(conn,owner,draft["id"]),repo.get_draft(conn,repo.scoped_scenario(conn,owner,draft["id"])))==draft
        assert conn.execute("PRAGMA user_version").fetchone()[0]==6
        assert conn.execute("SELECT COUNT(*) FROM recording_originals").fetchone()[0]==0
    assert len(list(root.glob("*.backup")))==1


# Exact 289-byte prefix of synthetic Chromium MediaRecorder output recovered
# from CI 49575514886, trace resource c6e2a11b34bf749a9bbb759e8be9d2d7532d4ddc.weba.
# Ends at a complete SimpleBlock; includes two unknown-size clusters.
# SHA-256 of prefix: 3d0cdb8f2b8392dacd16fbbd7309fb0a0155b67da67e915ac401dacbda62c703.
CHROMIUM_STREAM_PREFIX = bytes.fromhex(
    "1a45dfa39f4286810142f7810142f2810442f381084282847765626d4287810442858102"
    "1853806701ffffffffffffff1549a966992ad7b1830f42404d80864368726f6d655741864368726f6d65"
    "1654ae6bbfaebdd7810173c587fb85f2317508248381028686415f4f505553"
    "63a2934f707573486561640101000080bb0000000000e18db584473b80009f810162648120"
    "1f43b67501ffffffffffffffe78100"
    "a38c81000080fb03fffefffefffea38c81003c80fb03fffefffefffe"
    "a38c81007880fb03fffefffefffea38c8100b480fb03fffefffefffe"
    "a38c8100f080fb03fffefffefffe"
    "1f43b67501ffffffffffffffe782012c"
    "a38c81000080fb03fffefffefffea38c81003c80fb03fffefffefffe"
    "a38c81007880fb03fffefffefffe"
)


def test_real_chromium_stream_cluster_boundaries():
    assert sha256(CHROMIUM_STREAM_PREFIX).hexdigest()=="3d0cdb8f2b8392dacd16fbbd7309fb0a0155b67da67e915ac401dacbda62c703"
    assert inspect_audio(CHROMIUM_STREAM_PREFIX)==("audio/webm",480)
    for malformed in (CHROMIUM_STREAM_PREFIX[:-1], CHROMIUM_STREAM_PREFIX+b"\x1f\x43",
                      CHROMIUM_STREAM_PREFIX+b"\xa3\xff"):
        with pytest.raises(InvalidAudio):
            inspect_audio(malformed)


def test_unknown_cluster_packet_payload_and_duration_bound():
    # The next Cluster ID in compressed bytes is not a real boundary.
    data=webm(packet=b"\xf8\x1f\x43\xb6\x75")
    assert inspect_audio(data)==("audio/webm",20)
    # A complete additional cluster with a timestamp beyond the limit.
    late=ebml(0x1F43B675,ebml(0xE7,(60000).to_bytes(4,"big"))+
              ebml(0xA3,b"\x81\x00\x00\x80\xf8\xff\xfe"))
    with pytest.raises(InvalidAudio):
        inspect_audio(CHROMIUM_STREAM_PREFIX+late)


def test_studio_connection_lifecycle_concurrent_reads_and_writes(env):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Lock

    db,org,ids,profile,version=env
    gate=Barrier(4)
    state_lock=Lock()
    active=0
    peak=0

    def worker(index):
        nonlocal active,peak
        gate.wait(timeout=10)
        for step in range(8):
            with db.connection(write=(step%2==0)) as conn:
                with state_lock:
                    active+=1
                    peak=max(peak,active)
                try:
                    assert conn.execute("SELECT id FROM organizations WHERE id=?",(org,)).fetchone()[0]==org
                    if step%2==0:
                        conn.execute("UPDATE organizations SET name=? WHERE id=?",(f"Synthetic {index}:{step}",org))
                    time.sleep(.002)
                finally:
                    with state_lock:
                        active-=1

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures=[pool.submit(worker,i) for i in range(4)]
        for future in futures:
            future.result(timeout=30)
    assert peak==1
    with db.connection() as conn:
        assert conn.execute("PRAGMA quick_check").fetchone()[0]=="ok"


def test_studio_path_checks_preserve_live_sqlite_writer_lock(tmp_path):
    import subprocess
    import sys

    root=tmp_path/"studio";root.mkdir(mode=0o700)
    db=StudioDB(root/"state.db",protected=(tmp_path/"middleware.db",tmp_path/"staging.db"))
    db.initialize()
    # Independent process, not another sqlite connection sharing the
    # parent's SQLite lock bookkeeping. No writes in the probe.
    probe="""import sqlite3,sys
c=sqlite3.connect(sys.argv[1],timeout=0.1)
try:
    c.execute("BEGIN IMMEDIATE")
except sqlite3.OperationalError as e:
    if e.sqlite_errorcode != sqlite3.SQLITE_BUSY:
        raise
    print("locked")
else:
    c.rollback()
    print("acquired")
finally:
    c.close()
"""
    def result():
        return subprocess.run([sys.executable,"-c",probe,str(db.path)],
                              capture_output=True,text=True,check=True,timeout=10).stdout.strip()
    with db.connection(write=True) as conn:
        conn.execute("INSERT INTO organizations VALUES('lock-probe','Synthetic')")
        assert result()=="locked"
        db._checked()
        with db.connection() as reader:
            assert reader.execute("SELECT COUNT(*) FROM organizations").fetchone()[0]==0
        assert result()=="locked"
    assert result()=="acquired"
