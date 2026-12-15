"""F12 offline experiments API. No dispatch or live admission."""
from fastapi import APIRouter, Query, Request
from pydantic import Field, field_validator
from .api import PREFIX, StrictModel, authenticated, path_id
from .graph import UUIDText
from . import auth, experiments as e, experience
from .campaigns import clean, LEADERS, READERS
import time

class Create(StrictModel):
    org_id: UUIDText
    design: e.Design

class Stop(StrictModel):
    evidence_ref: str = Field(min_length=1,max_length=256)

    @field_validator("evidence_ref")
    @classmethod
    def evidence(cls,v):
        return clean(v)

def experiment_router(store):
    r=APIRouter(prefix=PREFIX)

    def actor(conn,request,mutation=False):
        return auth.principal(conn,request,mutation=mutation)["user_id"]

    @r.get("/experiments")
    def list_experiments(request:Request,org_id:str,limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            org=path_id(org_id)
            auth.membership(conn,actor(conn,request),org,roles=READERS)
            rows=conn.execute("SELECT * FROM offline_experiments WHERE org_id=? ORDER BY created_at DESC,id LIMIT ? OFFSET ?",(org,limit,offset))
            return {"items":[e.view(x) for x in rows]}

    @r.post("/experiments",status_code=201)
    def create(body:Create,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return e.create(conn,actor(conn,request,True),body.org_id,body.design,request.state.request_id)

    @r.get("/experiments/{experiment_id}")
    def detail(experiment_id:str,request:Request):
        with store.connection() as conn:
            return e.view(e.scoped(conn,actor(conn,request),path_id(experiment_id)))

    @r.post("/experiments/{experiment_id}/assign",status_code=201)
    def assign(experiment_id:str,body:e.Assign,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return e.assign(conn,actor(conn,request,True),path_id(experiment_id),body,request.state.request_id)

    @r.get("/experiments/{experiment_id}/assignments")
    def assignments(experiment_id:str,request:Request,limit:int=Query(100,ge=1,le=200),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            row=e.scoped(conn,actor(conn,request),path_id(experiment_id))
            rows=conn.execute("SELECT * FROM offline_experiment_assignments WHERE org_id=? AND experiment_id=? ORDER BY identity LIMIT ? OFFSET ?",(row["org_id"],row["id"],limit,offset))
            return {"items":[dict(x) for x in rows],"offline_only":True,"live_authorized":False}

    @r.post("/experiments/{experiment_id}/observe",status_code=201)
    def observe(experiment_id:str,body:e.Observation,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            user=actor(conn,request,True)
            eid=path_id(experiment_id)
            result=e.observe(conn,user,eid,body,request.state.request_id)
            experience.collect_safely(conn,user,result["org_id"],request.state.request_id,
                                      experience.collect_observation,eid,body.identity)
            return result

    @r.post("/experiments/{experiment_id}/stop")
    def stop(experiment_id:str,body:Stop,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            user=actor(conn,request,True)
            row=e.scoped(conn,user,path_id(experiment_id),LEADERS)
            return e.stop(conn,user,row,"manual",body.evidence_ref,request.state.request_id,int(time.time()))

    @r.get("/experiments/{experiment_id}/report")
    def report(experiment_id:str,request:Request):
        with store.connection() as conn:
            return e.report(conn,actor(conn,request),path_id(experiment_id))
    return r
