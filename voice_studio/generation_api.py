"""Durable generation jobs. Provider output is never applied implicitly."""
import asyncio
import json
import time
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, Query
from fastapi.responses import JSONResponse
from pydantic import Field, field_validator

from . import auth, repositories as repo
from .api import PREFIX, StrictModel, authenticated, path_id
from .graph import (Graph, UUIDText, Key, Digest, Revision, canonical_uuid,
                    canonical_graph, canonical_json, graph_digest, hash_json)
from .generation import Brief, parse_proposal, choose
from . import knowledge as kb

ROLES = {"owner", "admin", "manager"}
TIMEOUT = 30
MAX_JOBS_PER_ORG = 500


class CreateJob(StrictModel):
    scenario_id: UUIDText
    voice_profile_id: UUIDText
    expected_revision: Revision
    idempotency_key: UUIDText
    brief: Brief
    knowledge: list[kb.Pin] = Field(default_factory=list,max_length=kb.MAX_PINS)

    @field_validator("scenario_id", "voice_profile_id", "idempotency_key")
    @classmethod
    def ids(cls, value):
        return canonical_uuid(value)


class ApplyJob(StrictModel):
    expected_revision: Revision
    expected_digest: Digest
    alternative_id: Key


def _scoped(conn, actor, job_id):
    row = conn.execute("SELECT * FROM generation_jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "not_found")
    auth.membership(conn, actor, row["org_id"], roles=ROLES)
    return dict(row)


def _expire(conn, row):
    if row["status"] == "running" and row["deadline"] <= int(time.time()):
        conn.execute("""UPDATE generation_jobs SET status='failed',error_code='generation_timeout'
            WHERE id=? AND status='running'""", (row["id"],))
        return dict(conn.execute("SELECT * FROM generation_jobs WHERE id=?", (row["id"],)).fetchone())
    return row


def _proposal(row):
    base = Graph.model_validate_json(row["base_graph"])
    if (graph_digest(base) != row["base_digest"] or base.revision != row["base_revision"]
            or base.scenario_id != row["scenario_id"]):
        raise RuntimeError("generation base integrity failed")
    if row["result_json"] is None or hash_json(json.loads(row["result_json"])) != row["result_digest"]:
        raise RuntimeError("generation result integrity failed")
    return parse_proposal(row["result_json"], base, row["profile_id"])


def _result(conn,row):
    out = {k: row[k] for k in ("id","scenario_id","org_id","base_revision","base_digest",
           "provider","status","error_code","created_at","deadline","applied_revision",
           "applied_digest","selected_alternative")}
    out["knowledge"] = kb.job_knowledge(conn,row)
    out["brief"] = json.loads(row["brief_json"])
    out["base_graph"] = json.loads(row["base_graph"])
    if row["result_json"] is not None:
        out["proposal"] = _proposal(row).model_dump(mode="json")
    else:
        out["proposal"] = None
    return out


def _response(conn,row, request, *, created=False):
    if row["status"] == "failed":
        status = {"generation_invalid":422,"generation_timeout":504}.get(row["error_code"],503)
        return JSONResponse(status_code=status, content={"code":row["error_code"],
                            "request_id":request.state.request_id,"job_id":row["id"]})
    return JSONResponse(status_code=202 if row["status"]=="running" else 201 if created else 200,
                        content=_result(conn,row))


def generation_router(store, provider, *, timeout=TIMEOUT):
    router = APIRouter(prefix=PREFIX)
    # One provider call per app instance, no unbounded queue. Durable per-org
    # cap and per-account rate limits also bound stored jobs and abuse.
    slot = asyncio.Lock()

    @router.post("/generation/jobs")
    async def create(body: CreateJob, request: Request):
        authenticated(store, request, mutation=True)
        payload = body.model_dump(mode="json")
        # Preserve F05 idempotency digests for requests without knowledge.
        if not payload["knowledge"]:
            del payload["knowledge"]
        else:
            payload["knowledge"].sort(key=lambda p:p["version_id"])
        request_digest = hash_json(payload)
        with store.connection(write=True) as conn:
            actor = auth.principal(conn, request, mutation=True)["user_id"]
            scenario = repo.scoped_scenario(conn, actor, body.scenario_id, ROLES)
            org = scenario["org_id"]
            existing = conn.execute("""SELECT * FROM generation_jobs
                WHERE org_id=? AND actor_id=? AND request_key=?""",
                (org,actor,body.idempotency_key)).fetchone()
            if existing is not None:
                if existing["request_digest"] != request_digest:
                    raise HTTPException(409,"idempotency_conflict")
                return _response(conn,_expire(conn,dict(existing)),request)
            base = repo.get_draft(conn,scenario)
            if base.revision != body.expected_revision:
                raise HTTPException(409,"revision_conflict")
            if (not body.brief.goal or not body.brief.product or base.revision >= 2**31-1
                    or len(canonical_graph(base).encode('utf-8')) > 128*1024):
                raise HTTPException(422,"invalid_request")
            repo.get_voice_profile(conn,actor,org,body.voice_profile_id)
            knowledge = kb.resolve_pins(conn,actor,org,body.knowledge)
            if slot.locked():
                raise HTTPException(429,"rate_limited")
            now = int(time.time())
            conn.execute("""UPDATE generation_jobs SET status='failed',error_code='generation_timeout'
                WHERE org_id=? AND status='running' AND deadline<=?""",(org,now))
            if conn.execute("SELECT 1 FROM generation_jobs WHERE org_id=? AND status='running'",(org,)).fetchone():
                raise HTTPException(429,"rate_limited")
            if conn.execute("SELECT COUNT(*) FROM generation_jobs WHERE org_id=?",(org,)).fetchone()[0]>=MAX_JOBS_PER_ORG:
                raise HTTPException(429,"rate_limited")
            job_id = str(uuid4())
            conn.execute("""INSERT INTO generation_jobs
                (id,org_id,scenario_id,actor_id,request_key,request_digest,base_revision,base_digest,
                 base_graph,brief_json,profile_id,provider,status,created_at,deadline,knowledge_digest)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'running',?,?,?)""",
                (job_id,org,body.scenario_id,actor,body.idempotency_key,request_digest,
                 base.revision,graph_digest(base),canonical_graph(base),
                 canonical_json(body.brief.model_dump()),body.voice_profile_id,provider.name,
                 now,now+max(1,int(timeout))+2,hash_json([{"version_id":v["id"],"digest":v["digest"]} for v in knowledge])))
            conn.executemany("INSERT INTO generation_knowledge VALUES(?,?,?,?)",[(org,job_id,v["id"],v["digest"]) for v in knowledge])
            auth.audit(conn,request.state.request_id,"generation_create","success",
                       org_id=org,actor_id=actor,entity_id=job_id)
        # Provider is asynchronous, receives only data and no DB connection.
        # Commit before invocation. On process loss, replay/GET expires the
        # running row instead of invoking a second potentially paid request.
        code, result = None, None
        try:
            async with slot:
                raw = await asyncio.wait_for(provider.generate(body.brief,base,body.voice_profile_id,knowledge=kb.provider_context(knowledge)) if knowledge else provider.generate(body.brief,base,body.voice_profile_id),
                                             timeout=timeout)
            result = parse_proposal(raw,base,body.voice_profile_id)
        except (asyncio.TimeoutError, TimeoutError):
            code = "generation_timeout"
        except (ValueError, TypeError, RecursionError):
            code = "generation_invalid"
        except Exception:
            code = "generation_provider_failed"
        with store.connection(write=True) as conn:
            row = _expire(conn,dict(conn.execute("SELECT * FROM generation_jobs WHERE id=?",(job_id,)).fetchone()))
            if row["status"] == "running":
                if code:
                    conn.execute("UPDATE generation_jobs SET status='failed',error_code=? WHERE id=?",(code,job_id))
                else:
                    value = result.model_dump(mode="json")
                    conn.execute("""UPDATE generation_jobs SET status='ready',result_json=?,result_digest=?
                        WHERE id=?""",(canonical_json(value),hash_json(value),job_id))
                auth.audit(conn,request.state.request_id,"generation_complete","failed" if code else "success",
                           org_id=org,actor_id=actor,entity_id=job_id)
        # Commit terminal status even if session/membership changed mid-call.
        with store.connection() as conn:
            current_actor = auth.principal(conn,request,mutation=True)["user_id"]
            row = _scoped(conn,current_actor,job_id)
            return _response(conn,row,request,created=True)

    @router.get("/generation/jobs")
    def list_jobs(request: Request, scenario_id: str, limit: int = Query(20, ge=1, le=50),
                  offset: int = Query(0, ge=0, le=500)):
        with store.connection(write=True) as conn:
            actor = auth.principal(conn,request)["user_id"]
            scenario = repo.scoped_scenario(conn,actor,path_id(scenario_id),ROLES)
            rows = conn.execute("""SELECT * FROM generation_jobs WHERE org_id=? AND scenario_id=?
                ORDER BY created_at DESC,id DESC LIMIT ? OFFSET ?""",
                (scenario["org_id"],scenario["id"],limit,offset)).fetchall()
            items = []
            for item in rows:
                row = _expire(conn,dict(item))
                items.append({k:row[k] for k in ("id","status","base_revision","provider","created_at")})
            return {"items":items}

    @router.get("/generation/jobs/{job_id}")
    def get(job_id: str, request: Request):
        with store.connection(write=True) as conn:
            actor = auth.principal(conn,request)["user_id"]
            return _result(conn,_expire(conn,_scoped(conn,actor,path_id(job_id))))

    @router.post("/generation/jobs/{job_id}/apply")
    def apply(job_id: str, body: ApplyJob, request: Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            actor = auth.principal(conn,request,mutation=True)["user_id"]
            row = _scoped(conn,actor,path_id(job_id))
            scenario = repo.scoped_scenario(conn,actor,row["scenario_id"],ROLES)
            current = repo.get_draft(conn,scenario)
            if body.expected_revision != row["base_revision"] or body.expected_digest != row["base_digest"]:
                raise HTTPException(409,"revision_conflict")
            if row["status"] == "applied":
                if (body.alternative_id == row["selected_alternative"]
                        and current.revision == row["applied_revision"]
                        and graph_digest(current) == row["applied_digest"]):
                    return repo.draft_result(scenario,current)
                raise HTTPException(409,"revision_conflict")
            if row["status"] != "ready":
                raise HTTPException(409,"invalid_state")
            if current.revision != row["base_revision"] or graph_digest(current) != row["base_digest"]:
                raise HTTPException(409,"revision_conflict")
            kb.job_knowledge(conn,row)
            try:
                graph = choose(_proposal(row),body.alternative_id)
            except ValueError:
                raise HTTPException(422,"generation_invalid") from None
            result = repo.update_draft(conn,actor,row["scenario_id"],current.revision,graph,request.state.request_id)
            conn.execute("""UPDATE generation_jobs SET status='applied',applied_revision=?,
                applied_digest=?,selected_alternative=? WHERE id=? AND status='ready'""",
                (result["revision"],result["graph_digest"],body.alternative_id,row["id"]))
            auth.audit(conn,request.state.request_id,"generation_apply","success",
                       org_id=row["org_id"],actor_id=actor,entity_id=row["id"])
            return result

    @router.post("/generation/jobs/{job_id}/reject")
    def reject(job_id: str, request: Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            actor = auth.principal(conn,request,mutation=True)["user_id"]
            row = _scoped(conn,actor,path_id(job_id))
            if row["status"] == "rejected":
                return _result(conn,row)
            if row["status"] != "ready":
                raise HTTPException(409,"invalid_state")
            conn.execute("UPDATE generation_jobs SET status='rejected' WHERE id=?",(row["id"],))
            auth.audit(conn,request.state.request_id,"generation_reject","success",
                       org_id=row["org_id"],actor_id=actor,entity_id=row["id"])
            return _result(conn,_scoped(conn,actor,row["id"]))

    return router
