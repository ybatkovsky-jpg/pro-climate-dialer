"""Bounded deterministic offline simulation using F09; no external providers."""
import asyncio
from dataclasses import asdict
from hashlib import sha256
from typing import Literal
from pydantic import Field, field_validator
from core.streaming_contracts import TELEPHONY_PCM, Recognition
from .api import StrictModel
from .graph import UUIDText, normalized_text
from .runtime_router import Classification, Intent, Evidence, validate_pin, Session
from .offline_recorded import open_recorded_version, OfflineRecordedResponse, run_offline_recorded
from .recorded_player import PlaybackError
from uuid import uuid4

class Turn(StrictModel):
    text:str=Field(min_length=1,max_length=1000)
    intent:Literal["interested","price","busy","details","conditioning","ventilation","opt_out","refusal","unsafe","unknown"]="unknown"
    confidence:float=Field(default=1,ge=0,le=1)
    barge_in:bool=False

    @field_validator("text")
    @classmethod
    def clean(cls,v):
        return normalized_text(v)

class SimulationRequest(StrictModel):
    version_id:UUIDText
    mode:Literal["text","audio"]="text"
    turns:list[Turn]=Field(default_factory=list,max_length=30)

class OfflineMedia:
    input_format=TELEPHONY_PCM
    def __init__(self):
        self.input=asyncio.Queue(maxsize=32)
        self.frames_in=self.frames_out=self.flushes=0
        self.block=False
        self.entered=asyncio.Event()
        self.pending=0
    async def write(self,data):
        self.entered.set()
        if self.block:
            await asyncio.Event().wait()
        self.frames_out+=1
        self.pending+=len(data)
        await asyncio.sleep(0)
    async def flush(self):
        self.flushes+=1
        self.pending=0
    async def receive(self):
        data=await self.input.get()
        if data is None:raise ConnectionError("script_end")
        self.frames_in+=1
        return data
    async def speech(self):
        for frame in [b"\x00\x40"*160]*4+[bytes(320)]*6:
            await self.input.put(frame)

class ScriptSTT:
    input_format=TELEPHONY_PCM
    def __init__(self):
        self.texts=asyncio.Queue(maxsize=1)
    async def recognize(self,audio):
        async for _ in audio:pass
        yield Recognition(await self.texts.get(),True)

async def simulate(db,actor,body):
    graph,m,load=open_recorded_version(db,actor,body.version_id,published_only=True)
    # Verify every pinned clip even when its branch is not visited.
    assets=validate_pin(graph,m,Session(str(uuid4()),m["graph_digest"],m["digest"]))
    for asset in assets.values():
        load(asset)
    media=OfflineMedia()
    classifications=[]
    next_turn=0
    async def classify(text):
        nonlocal next_turn
        t=body.turns[next_turn]
        if text!=t.text:
            raise PlaybackError("script_mismatch")
        next_turn+=1
        classifications.append({"turn":next_turn,"intent":t.intent,"confidence":t.confidence,"evidence":[0,len(text)]})
        return Classification(Intent(t.intent),t.confidence,(Evidence(0,len(text)),))
    port=OfflineRecordedResponse(media,graph,m,load,classify)
    termination="script_exhausted"
    async def wait_until(predicate,task):
        while not predicate():
            if task.done():
                await task
                return False
            await asyncio.sleep(.001)
        return True
    async def text_run():
        await port.respond("",greeting=True)
        for t in body.turns:
            if port.terminal:break
            await port.respond(t.text)
        return "dialogue_terminal" if port.terminal else "script_exhausted"
    async def audio_run():
        stt=ScriptSTT()
        task=asyncio.create_task(run_offline_recorded(media,stt,port,pause_frames=5,input_timeout_s=8,
            max_turns=graph.limits.max_turns))
        try:
            for i,t in enumerate(body.turns):
                # A barge-in belongs to the previous response, including greeting.
                if t.barge_in:
                    if not await wait_until(lambda:media.block and media.entered.is_set(),task):break
                else:
                    if not await wait_until(lambda:port._started and not port._busy,task):break
                if task.done() or port.terminal:break
                media.block=i+1<len(body.turns) and body.turns[i+1].barge_in
                media.entered.clear()
                await stt.texts.put(t.text)
                await media.speech()
                if not await wait_until(lambda:next_turn>i,task):break
            if not task.done():
                await wait_until(lambda:not port._busy,task)
            if task.done() or port.terminal:
                result=await task
                return result["termination_reason"]
            return "script_exhausted"
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
    try:
        async with asyncio.timeout(min(30,graph.limits.max_duration_s)):
            if body.mode=="audio":
                media.block=bool(body.turns and body.turns[0].barge_in)
                termination=await audio_run()
            else:
                if any(t.barge_in for t in body.turns):
                    raise PlaybackError("audio_mode_required")
                termination=await text_run()
    finally:
        await port.close()
    entries={e["utterance_id"]:e for e in m["entries"]}
    events=[{**e,"sha256":entries[e["utterance"]]["pcm_sha256"] if e["asset"] else None}
            for e in port.events]
    return {"offline_only":True,"mode":body.mode,"graph_digest":m["graph_digest"],
        "manifest_digest":m["digest"],"events":events,"classifications":classifications,
        "flushes":media.flushes,"barge_in":sum(e["delivery"]=="interrupted" for e in events),
        "frames_out":media.frames_out,"outcome":port.outcome,"terminal":port.terminal,
        "termination":termination,"turns_consumed":next_turn}
