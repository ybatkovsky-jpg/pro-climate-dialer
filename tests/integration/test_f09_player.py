"""F09b recorded PCM, cancellation and integrity; offline fake sink only."""
import asyncio
from dataclasses import replace
from hashlib import sha256
import pytest
from core.streaming_contracts import TELEPHONY_PCM
from voice_studio.graph import hash_json
from voice_studio.runtime_router import route
from voice_studio.recorded_player import RecordedResponsePlayer,Clip,PlaybackError
from tests.integration.test_f09_router import pinned

RAW=b"\x01\x02"*400

class Sink:
    input_format=TELEPHONY_PCM
    def __init__(self):
        self.frames=[]
        self.queued=[]
        self.flushes=0
        self.entered=asyncio.Event()
        self.block=False
        self.fail=False
        self.fail_flush=False
    async def write(self,pcm):
        self.entered.set()
        if self.block:
            await asyncio.Event().wait()
        if self.fail:raise OSError("sink failure")
        self.frames.append(pcm)
        self.queued.append(pcm)
        await asyncio.sleep(0)
    async def flush(self):
        self.flushes+=1
        if self.fail_flush:raise OSError("flush failure")
        self.queued.clear()

def setup(pinned,sink,loader=None):
    g,m,s=pinned
    for e in m["entries"]:e["pcm_sha256"]=sha256(RAW).hexdigest()
    m["digest"]=hash_json({k:m[k] for k in ("version_id","voice_profile_id","graph_digest","entries")})
    s=replace(s,manifest_digest=m["digest"])
    d=route(g,m,s)
    load=loader or (lambda a:Clip(a,len(RAW),50,RAW))
    return RecordedResponsePlayer(sink,g,m,s,load,timeout=.1),d

def test_play_and_restart(pinned):
    async def run():
        sink=Sink();p,d=setup(pinned,sink)
        for _ in range(2):
            r=await p.play(d.utterance_id,d.asset)
            assert r.status=="delivered" and r.frames==3
        assert b"".join(sink.frames)==RAW*2
        assert all(0<len(x)<=320 and len(x)%2==0 for x in sink.frames)
    asyncio.run(run())

@pytest.mark.parametrize("kind",["missing","hash","size","duration","wrong_asset","odd"])
def test_integrity_before_write(pinned,kind):
    async def run():
        sink=Sink()
        def load(a):
            if kind=="missing":raise FileNotFoundError()
            c=Clip(a,len(RAW),50,RAW)
            return {"hash":lambda:replace(c,data=b"x"*len(RAW)),
                    "size":lambda:replace(c,size=2),
                    "duration":lambda:replace(c,duration_ms=51),
                    "wrong_asset":lambda:replace(c,asset=replace(a,id="wrong")),
                    "odd":lambda:replace(c,size=3,data=b"abc")}[kind]()
        p,d=setup(pinned,sink,load)
        with pytest.raises(PlaybackError,match="missing_clip" if kind=="missing" else "changed_clip"):
            await p.play(d.utterance_id,d.asset)
        assert not sink.frames and p.closed
        with pytest.raises(PlaybackError,match="player_closed"):await p.play(d.utterance_id,d.asset)
    asyncio.run(run())

def test_barge_during_write_and_exclusive(pinned):
    async def run():
        sink=Sink();sink.block=True;p,d=setup(pinned,sink)
        task=asyncio.create_task(p.play(d.utterance_id,d.asset))
        await sink.entered.wait()
        with pytest.raises(PlaybackError,match="playback_busy"):await p.play(d.utterance_id,d.asset)
        await p.barge_in()
        assert (await task).status=="interrupted"
        assert not sink.frames and not sink.queued and sink.flushes==1
        await asyncio.sleep(0)
        assert not sink.frames
        sink.block=False
        assert (await p.play(d.utterance_id,d.asset)).status=="delivered"
        assert b"".join(sink.frames)==RAW
    asyncio.run(run())

def test_barge_discards_already_queued_frames(pinned):
    async def run():
        sink=Sink();p,d=setup(pinned,sink)
        original=sink.write
        async def write(data):
            if sink.frames:await asyncio.Event().wait()
            await original(data)
        sink.write=write
        task=asyncio.create_task(p.play(d.utterance_id,d.asset))
        await sink.entered.wait()
        await p.barge_in()
        assert (await task).status=="interrupted"
        assert len(sink.frames)==1 and not sink.queued
        await asyncio.sleep(0)
        assert len(sink.frames)==1
    asyncio.run(run())

@pytest.mark.parametrize("kind",["disconnect","sink_error","flush_error","external_cancel"])
def test_stop_paths(pinned,kind):
    async def run():
        sink=Sink();sink.block=kind!="sink_error";sink.fail=kind=="sink_error"
        sink.fail_flush=kind=="flush_error"
        p,d=setup(pinned,sink)
        task=asyncio.create_task(p.play(d.utterance_id,d.asset))
        await sink.entered.wait()
        if kind=="disconnect":
            await p.disconnect();assert (await task).status=="interrupted"
        elif kind=="sink_error":
            with pytest.raises(PlaybackError,match="sink_error"):await task
        elif kind=="flush_error":
            with pytest.raises(OSError):await p.barge_in()
            assert (await task).status=="interrupted"
        else:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):await task
        assert sink.flushes==1 and not sink.frames
        if kind!="external_cancel":
            assert p.closed
            with pytest.raises(PlaybackError,match="player_closed"):await p.play(d.utterance_id,d.asset)
    asyncio.run(run())

def test_cancel_resistant_write_poisoned(pinned):
    async def run():
        sink=Sink();p,d=setup(pinned,sink)
        release=asyncio.Event()
        async def write(data):
            sink.entered.set()
            try:await asyncio.Event().wait()
            except asyncio.CancelledError:await release.wait()
        sink.write=write
        task=asyncio.create_task(p.play(d.utterance_id,d.asset))
        await sink.entered.wait()
        try:
            with pytest.raises(PlaybackError,match="playback_cancellation_stalled"):await p.barge_in()
            assert p.closed
            with pytest.raises(PlaybackError,match="player_closed"):await p.play(d.utterance_id,d.asset)
        finally:
            release.set()
            assert (await task).status=="interrupted"
        assert not sink.frames
    asyncio.run(run())


@pytest.mark.parametrize("completion",["timeout","normal","error"])
def test_swallowed_cancel_completion_is_poisoned(pinned,completion):
    """No clock race: explicitly control completion after cancellation."""
    async def run():
        sink=Sink();p,d=setup(pinned,sink)
        async def write(data):
            sink.entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if completion=="timeout":raise TimeoutError("write deadline")
                if completion=="error":raise OSError("write teardown")
                return
        sink.write=write
        task=asyncio.create_task(p.play(d.utterance_id,d.asset))
        await sink.entered.wait()
        with pytest.raises(PlaybackError,match="playback_cancellation_stalled"):
            await p.barge_in()
        assert (await task).status=="interrupted"
        assert p.closed and sink.flushes==1 and not sink.frames
        with pytest.raises(PlaybackError,match="player_closed"):
            await p.play(d.utterance_id,d.asset)
    asyncio.run(run())


def test_write_deadline_without_barge_in(pinned):
    async def run():
        sink=Sink();sink.block=True;p,d=setup(pinned,sink)
        with pytest.raises(PlaybackError,match="sink_error"):
            await asyncio.wait_for(p.play(d.utterance_id,d.asset),timeout=2)
        assert p.closed and sink.flushes==1 and not sink.frames
    asyncio.run(run())

def test_resistant_write_receives_only_one_cancel(pinned):
    async def run():
        sink=Sink();p,d=setup(pinned,sink)
        release=asyncio.Event()
        stopped=asyncio.Event()
        cancellations=[]
        async def write(data):
            sink.entered.set()
            try:
                while not release.is_set():
                    try:await release.wait()
                    except asyncio.CancelledError:cancellations.append(1)
            finally:stopped.set()
        sink.write=write
        task=asyncio.create_task(p.play(d.utterance_id,d.asset))
        await sink.entered.wait()
        try:
            with pytest.raises(PlaybackError,match="playback_cancellation_stalled"):
                await p.barge_in()
            assert p.closed and cancellations==[1]
            assert sink.flushes==0 and not stopped.is_set()
            assert not sink.frames
            with pytest.raises(PlaybackError,match="player_closed"):
                await p.play(d.utterance_id,d.asset)
        finally:
            release.set()
            await asyncio.wait_for(stopped.wait(),timeout=2)
            assert (await task).status=="interrupted"
    asyncio.run(run())
