"""F09 offline response port. No production composition root or live admission."""
from copy import deepcopy
from dataclasses import replace
from uuid import uuid4
import asyncio
from fastapi import HTTPException
from . import recording, repositories
from .pcm_assets import PCMStore, derivative, manifest as build_manifest
from .runtime_router import Session, route, stop, CRITICAL, Classification
from .recorded_player import RecordedResponsePlayer, Clip, PlaybackError
from .graph import Say, Ask, Graph
from core.duplex_conversation import duplex_conversation

def open_recorded_version(db,actor,version_id,*,published_only=False):
    """Trusted local caller; recheck org, approval, consent and pinned assets."""
    files=PCMStore(db)
    with db.connection() as conn:
        v=recording.approved_version(conn,actor,version_id)
        graph=repositories.verify_version(conn,v)
        # verify_version returns the validated graph in the repository contract.
        if not isinstance(graph,Graph):
            graph=Graph.model_validate_json(v["graph_json"])
        if published_only:
            from .publication import read_publication
            m=read_publication(conn,actor,version_id)["manifest"]
        else:
            m=build_manifest(conn,actor,version_id,files)
        if not m["ready"]:
            raise PlaybackError("manifest_not_ready")
        org=v["org_id"]
    def load(asset):
        try:
            with db.connection() as conn:
                current=recording.approved_version(conn,actor,version_id)
                if current["org_id"]!=org or current["graph_digest"]!=m["graph_digest"]:
                    raise PlaybackError("changed_clip")
                if recording.consent_view(conn,org,m["voice_profile_id"])["status"]!="active":
                    raise PlaybackError("consent_required")
                a=recording.asset_view(conn,actor,asset.original_id)
                assignment=recording.assignment(conn,actor,a["assignment_id"])
                p=derivative(conn,a)
                if (a["org_id"]!=org or assignment["version_id"]!=version_id or
                    a["original_sha256"]!=asset.original_sha256 or p is None or
                    p["id"]!=asset.id or p["sha256"]!=asset.sha256 or p["qc_state"]!="passed"):
                    raise PlaybackError("changed_clip")
                files.original(a)
                data=files.read_pcm(p)
                return Clip(asset,p["size"],p["duration_ms"],data)
        except HTTPException as exc:
            code=exc.detail if exc.detail in ("missing_clip","changed_clip","consent_required") else "clip_unavailable"
            raise PlaybackError(code) from exc
    return graph,m,load

class OfflineRecordedResponse:
    """One local session. Interrupted questions cannot capture facts."""
    def __init__(self,media,graph,manifest,load,classifier,*,timeout=.5):
        self.graph=graph.model_copy(deep=True)
        self.manifest=deepcopy(manifest)
        self.state=Session(str(uuid4()),self.manifest["graph_digest"],self.manifest["digest"])
        self.player=RecordedResponsePlayer(media,self.graph,self.manifest,self.state,load,timeout=timeout)
        self.classifier=classifier
        self.events=[]
        self.terminal=False
        self._question_delivered=False
        self._started=False
        self._busy=False
        self._nodes={n.id:n for n in self.graph.nodes}
        self.outcome=None

    def summary(self):
        return {"outcome":self.outcome,"terminal":self.terminal,"events":list(self.events),
                "manifest_digest":self.state.manifest_digest,"graph_digest":self.state.version_digest}

    async def respond(self,transcript,*,greeting=False):
        if self.terminal or self._busy or self.player.closed:
            raise PlaybackError("session_closed_or_busy")
        self._busy=True
        try:
            if greeting:
                if self._started:raise PlaybackError("duplicate_greeting")
                self._started=True
                decision=route(self.graph,self.manifest,self.state)
            else:
                if not self._started:raise PlaybackError("greeting_required")
                c=await self.classifier(transcript)
                if not self._question_delivered and not (isinstance(c,Classification) and c.intent in CRITICAL):
                    c=None
                decision=route(self.graph,self.manifest,self.state,c,transcript=transcript)
            while True:
                self.state=decision.state
                self._question_delivered=False
                event={"node":decision.next_node,"utterance":decision.utterance_id,
                       "asset":decision.asset.id if decision.asset else None,
                       "reason":decision.reason,"delivery":"not_required"}
                self.events.append(event)
                if decision.asset:
                    event["delivery"]="pending"
                    try:
                        result=await self.player.play(decision.utterance_id,decision.asset)
                    except asyncio.CancelledError:
                        event["delivery"]="interrupted"
                        raise
                    except Exception:
                        event["delivery"]="failed"
                        raise
                    event["delivery"]=result.status
                    if result.status!="delivered":
                        raise PlaybackError("unexpected_interruption")
                if self.state.ended:
                    self.terminal=True
                    self.outcome=decision.outcome
                    return
                node=self._nodes[decision.next_node]
                if isinstance(node,Ask):
                    self._question_delivered=True
                    return
                if not isinstance(node,Say):
                    raise PlaybackError("invalid_node")
                decision=route(self.graph,self.manifest,self.state)
        except asyncio.CancelledError:
            if self.state.ended or self.player.closed:
                self.terminal=True
                self.outcome="technical_failure"
            raise
        except Exception:
            self.terminal=True
            self.state=replace(self.state,ended=True)
            self.outcome="technical_failure"
            raise
        finally:
            self._busy=False

    async def close(self):
        self.terminal=True
        self.state=replace(self.state,ended=True)
        if self.outcome is None:self.outcome="technical_failure"
        await self.player.disconnect()

async def run_offline_recorded(media,stt,port,**settings):
    """Explicit offline entry point. Caller supplies an offline MediaSink/receive."""
    try:
        return await duplex_conversation(media,stt,None,None,response_port=port,**settings)
    finally:
        await port.close()
