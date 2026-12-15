"""Authenticated offline simulations and org-scoped run history."""
import asyncio
import json
import time
from uuid import uuid4
from fastapi import APIRouter, HTTPException, Query, Request
from . import auth, publication, experience
from .api import PREFIX, authenticated, path_id
from .graph import canonical_json
from .simulation import SimulationRequest, simulate
from .recorded_player import PlaybackError

def simulation_router(store):
    r=APIRouter(prefix=PREFIX)
    slots=asyncio.Semaphore(2)

    @r.post("/simulations",status_code=201)
    async def execute(body:SimulationRequest,request:Request):
        user=authenticated(store,request,mutation=True)
        actor=user["user_id"]
        with store.connection() as conn:
            p=publication.read_publication(conn,actor,body.version_id)
        if slots.locked():
            raise HTTPException(429,"rate_limited")
        async with slots:
            status="complete"
            try:
                result=await simulate(store,actor,body)
            except PlaybackError as exc:
                code=str(exc)
                if code not in ("missing_clip","changed_clip","consent_required","clip_unavailable","audio_mode_required"):
                    code="simulation_failed"
                result={"offline_only":True,"terminal":True,"outcome":"technical_failure","error":code}
                status="failed"
            except (TimeoutError,ConnectionError,ValueError):
                result={"offline_only":True,"terminal":True,"outcome":"technical_failure","error":"simulation_failed"}
                status="failed"
            run_id=str(uuid4())
            with store.connection(write=True) as conn:
                current=auth.principal(conn,request,mutation=True)["user_id"]
                if current!=actor:raise HTTPException(403,"forbidden")
                publication.read_publication(conn,actor,body.version_id)
                conn.execute("""INSERT INTO simulation_runs(org_id,id,version_id,graph_digest,fixture_set,
                    seed,model_revision,status,results_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                    (p["org_id"],run_id,body.version_id,p["graph_digest"],"f10-script-v1",0,
                     "scripted-v1",status,canonical_json(result),int(time.time())))
                auth.audit(conn,request.state.request_id,"simulation_execute",status,
                           org_id=p["org_id"],actor_id=actor,entity_id=run_id)
                experience.collect_safely(conn,actor,p["org_id"],request.state.request_id,
                                          experience.collect_simulation,run_id)
            return {"id":run_id,"version_id":body.version_id,"status":status,"result":result}

    @r.get("/simulations")
    def history(request:Request,org_id:str,limit:int=Query(20,ge=1,le=50),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            org=path_id(org_id)
            auth.membership(conn,actor,org,roles={"owner","admin"})
            rows=conn.execute("""SELECT id,version_id,graph_digest,status,results_json,created_at
                FROM simulation_runs WHERE org_id=? AND fixture_set='f10-script-v1'
                ORDER BY created_at DESC,id LIMIT ? OFFSET ?""",(org,limit,offset))
            return {"items":[{"id":x["id"],"version_id":x["version_id"],"graph_digest":x["graph_digest"],
                "status":x["status"],"result":json.loads(x["results_json"]),"created_at":x["created_at"]} for x in rows]}
    return r
