"""F13 offline experience API; no graph mutations or call admission."""
from typing import Annotated, Literal
from fastapi import APIRouter, Query, Request, HTTPException
from pydantic import Field, model_validator
from .api import PREFIX, StrictModel, authenticated, path_id
from .graph import UUIDText
from .campaigns import identity, READERS
from . import auth, experience as e

class Collect(StrictModel):
    org_id: UUIDText
    source: e.Source
    simulation_id: UUIDText|None = None
    experiment_id: UUIDText|None = None
    identity: str|None = Field(default=None,max_length=40)
    events: list[e.Event] = Field(default_factory=list,max_length=200)

    @model_validator(mode="after")
    def valid(self):
        if self.source=="manual_import":
            if not self.events or any((self.simulation_id,self.experiment_id,self.identity)):
                raise ValueError("manual import requires only events")
        elif self.source=="offline_simulation":
            if not self.simulation_id or self.events or self.experiment_id or self.identity:
                raise ValueError("simulation id required")
        elif not self.experiment_id or not self.identity or self.simulation_id or self.events:
            raise ValueError("experiment and identity required")
        if self.identity:
            self.identity=identity(self.identity)
        return self

class Sample(StrictModel):
    org_id: UUIDText
    filters: e.Filters = Field(default_factory=e.Filters)
    seed: str = Field(min_length=1,max_length=128)
    limit: int = Field(ge=1,le=200)

def experience_router(store):
    r=APIRouter(prefix=PREFIX)

    @r.post("/experience/events",status_code=201)
    def collect(body:Collect,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            actor=auth.principal(conn,request,mutation=True)["user_id"]
            rid=request.state.request_id
            if body.source=="manual_import":
                return e.manual_import(conn,actor,body.org_id,body.events,rid)
            if body.source=="offline_simulation":
                return e.collect_simulation(conn,actor,body.org_id,body.simulation_id,rid)
            return e.collect_observation(conn,actor,body.org_id,body.experiment_id,body.identity,rid)

    @r.get("/experience/events")
    def events(request:Request,org_id:str,filters:Annotated[e.Filters,Query()],
               limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            return e.list_events(conn,actor,path_id(org_id),filters,limit,offset)

    @r.get("/experience/analytics")
    def analytics(request:Request,org_id:str,filters:Annotated[e.Filters,Query()]):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            return e.analytics(conn,actor,path_id(org_id),filters)

    @r.post("/experience/sample")
    def sample(body:Sample,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            actor=auth.principal(conn,request,mutation=True)["user_id"]
            return e.sample(conn,actor,body.org_id,body.filters,body.seed,body.limit,request.state.request_id)
    return r
