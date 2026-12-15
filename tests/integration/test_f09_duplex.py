"""F09c actual F08 files and the existing D06 duplex loop, no network/device."""
import asyncio
from hashlib import sha256
from fastapi.testclient import TestClient
import pytest
from core.streaming_contracts import TELEPHONY_PCM, Recognition
from voice_studio.app import create_app
from voice_studio.pcm_assets import PCMStore
from voice_studio.offline_recorded import open_recorded_version,OfflineRecordedResponse,run_offline_recorded
from voice_studio.runtime_router import Classification,Intent,Evidence
from voice_studio.recorded_player import PlaybackError
from tests.integration.test_f07_recording import env,signin,consent,assign,upload,P
from tests.integration.test_f08_pcm import wav as signal_wav

@pytest.fixture
def ready(env):
    db,org,ids,profile,version=env
    with TestClient(create_app(db),base_url="https://localhost") as owner, TestClient(create_app(db),base_url="https://localhost") as d:
        ho=signin(owner,"owner");hd=signin(d,"dictor")
        assert consent(owner,ho,org,profile,ids["dictor"]).status_code==200
        for u in owner.get(P+"/recording/versions/"+version+"/utterances").json()["items"]:
            a=assign(owner,ho,version,ids["dictor"],u["id"])
            r=upload(d,hd,a["id"],signal_wav())
            assert r.status_code==201,r.text
            p=owner.post(P+"/audio/assets/"+r.json()["id"]+"/process",headers=ho,json={})
            assert p.status_code==200,p.text
            assert p.json()["qc_state"]=="passed"
    graph,m,load=open_recorded_version(db,ids["owner"],version)
    return db,graph,m,load

class Media:
    input_format=TELEPHONY_PCM
    def __init__(self):
        self.input=asyncio.Queue()
        self.frames_in=self.frames_out=0
        self.frames=[];self.pending=[];self.flushes=0
        self.block=False;self.entered=asyncio.Event()
        self.flushed=asyncio.Event()
        self.fail_flush=False
    async def receive(self):
        x=await self.input.get()
        if x is None:raise ConnectionError("offline disconnect")
        self.frames_in+=1
        return x
    async def write(self,pcm):
        self.entered.set()
        if self.block:await asyncio.Event().wait()
        self.frames_out+=1;self.frames.append(pcm);self.pending.append(pcm)
        await asyncio.sleep(0)
    async def flush(self):
        self.flushes+=1
        if self.fail_flush:raise OSError("flush failure")
        self.pending.clear();self.flushed.set()
    def speech(self):
        for _ in range(4):self.input.put_nowait(b"\x00\x40"*160)
        for _ in range(6):self.input.put_nowait(bytes(320))

class STT:
    input_format=TELEPHONY_PCM
    def __init__(self):self.calls=0
    async def recognize(self,audio):
        async for _ in audio:pass
        self.calls+=1
        yield Recognition("ignored",False)
        yield Recognition("yes",True)

async def wait_for_event(port,node,status):
    async with asyncio.timeout(5):
        while not any(e["node"]==node and e["delivery"]==status for e in port.events):
            await asyncio.sleep(.001)

def test_duplex_f08_full_dialogue(ready):
    async def run():
        db,g,m,load=ready
        media=Media();stt=STT();calls=[]
        async def classify(text):
            calls.append(text)
            if len(calls)==1:
                media.block=True;media.entered.clear()
                return Classification(Intent.INTERESTED,.99,(Evidence(0,3),))
            media.block=False
            return Classification(Intent.DETAILS,.99,(Evidence(0,3),))
        port=OfflineRecordedResponse(media,g,m,load,classify)
        task=asyncio.create_task(run_offline_recorded(media,stt,port,pause_frames=5,input_timeout_s=8))
        try:
            await wait_for_event(port,"question","delivered")
            media.speech()
            await wait_for_event(port,"need","pending")
            await asyncio.wait_for(media.entered.wait(),5)
            before=len(media.frames)
            media.speech()
            await asyncio.wait_for(media.flushed.wait(),5)
            result=await asyncio.wait_for(task,8)
            assert result["pipeline_metrics"]["barge_in"]==1
            assert stt.calls==2 and calls==["yes","yes"]
            assert [(e["node"],e["delivery"]) for e in port.events]==[
                ("hello","delivered"),("question","delivered"),("need","interrupted"),("review","delivered")]
            assert port.events[-1]["reason"]=="fallback"
            assert port.outcome=="needs_review" and port.player.closed
            assert not port.state.facts
            entries={e["utterance_id"]:e for e in m["entries"]}
            for event in port.events:
                assert event["asset"]==entries[event["utterance"]]["pcm_id"]
            clip=next(e for e in m["entries"] if e["utterance_id"]=="bye")
            with db.connection() as conn:
                row=conn.execute("SELECT * FROM pcm_derivatives WHERE id=?",(clip["pcm_id"],)).fetchone()
                expected=PCMStore(db).read_pcm(row)
            assert b"".join(media.frames[before:])==expected
            assert media.flushes==1
            with db.connection() as conn:
                assert conn.execute("SELECT state FROM scenario_versions WHERE id=?",(m["version_id"],)).fetchone()[0]=="text_approved"
        finally:
            if not task.done():
                task.cancel();await asyncio.gather(task,return_exceptions=True)
    asyncio.run(run())

@pytest.mark.parametrize("kind",["disconnect","flush_error"])
def test_duplex_seam_failure(ready,kind):
    async def run():
        _,g,m,load=ready;media=Media();media.block=True
        media.fail_flush=kind=="flush_error"
        async def classify(text):raise AssertionError("no response after transport failure")
        port=OfflineRecordedResponse(media,g,m,load,classify)
        task=asyncio.create_task(run_offline_recorded(media,STT(),port,pause_frames=5,input_timeout_s=8))
        await asyncio.wait_for(media.entered.wait(),5)
        if kind=="disconnect":media.input.put_nowait(None)
        else:media.speech()
        with pytest.raises((ConnectionError,OSError)):
            await asyncio.wait_for(task,8)
        assert port.terminal and port.player.closed
        assert media.flushes==1 and not media.frames
        assert len(port.events)==1 and port.events[0]["delivery"] in ("failed","interrupted")
    asyncio.run(run())

@pytest.mark.parametrize("kind",["missing","changed"])
def test_real_f08_integrity_after_pin(ready,kind):
    async def run():
        db,g,m,load=ready;media=Media()
        e=next(e for e in m["entries"] if e["utterance_id"]=="hello")
        path=PCMStore(db).pcm_path(e["pcm_id"])
        if kind=="missing":path.unlink()
        else:path.write_bytes(b"bad")
        async def classify(text):raise AssertionError("no classification")
        port=OfflineRecordedResponse(media,g,m,load,classify)
        with pytest.raises(PlaybackError,match=kind+"_clip"):
            await run_offline_recorded(media,STT(),port,pause_frames=5)
        assert port.terminal and port.player.closed and not media.frames
    asyncio.run(run())
