"""F14 proposal draft/review API, no telephony."""
from typing import Literal
from fastapi import APIRouter, Query, Request
from pydantic import Field, field_validator
from .campaigns import clean
from . import auth, proposals as p
from .api import PREFIX, StrictModel, authenticated, path_id
from .graph import UUIDText, Revision, Digest

class Create(StrictModel):
    org_id: UUIDText
    proposal: p.Proposal

class Edit(StrictModel):
    expected_revision: Revision
    expected_digest: Digest
    proposal: p.Proposal

class Submit(StrictModel):
    expected_revision: Revision
    expected_digest: Digest

class Approve(StrictModel):
    expected_digest: Digest

class Reject(Approve):
    reason: str = Field(min_length=1,max_length=1000)

    @field_validator("reason")
    @classmethod
    def normalize(cls,value):
        return clean(value)

def proposal_router(store):
    r=APIRouter(prefix=PREFIX)
    def actor(conn,request,mutation=False):
        return auth.principal(conn,request,mutation=mutation)["user_id"]

    @r.get("/proposals/bases")
    def bases(request:Request,org_id:str,limit:int=Query(20,ge=1,le=50),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            return {"items":p.bases(conn,actor(conn,request),path_id(org_id),limit,offset)}

    @r.get("/proposals")
    def items(request:Request,org_id:str,status:Literal["draft","submitted","approved","rejected"]|None=None,
              limit:int=Query(20,ge=1,le=50),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            return {"items":p.list_items(conn,actor(conn,request),path_id(org_id),status,limit,offset)}

    @r.get("/proposals/{pid}")
    def detail(pid:str,request:Request):
        with store.connection() as conn:
            return p.get(conn,actor(conn,request),path_id(pid))

    @r.post("/proposals",status_code=201)
    def create(body:Create,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return p.create(conn,actor(conn,request,True),body.org_id,body.proposal,request.state.request_id)

    @r.patch("/proposals/{pid}/draft")
    def edit(pid:str,body:Edit,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return p.edit(conn,actor(conn,request,True),path_id(pid),body.expected_revision,body.expected_digest,body.proposal,request.state.request_id)

    @r.post("/proposals/{pid}/submit")
    def submit(pid:str,body:Submit,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return p.submit(conn,actor(conn,request,True),path_id(pid),body.expected_revision,body.expected_digest,request.state.request_id)
    @r.post("/proposals/{pid}/approve")
    def approve(pid:str,body:Approve,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return p.decide(conn,actor(conn,request,True),path_id(pid),body.expected_digest,
                            request.state.request_id,approve=True)

    @r.post("/proposals/{pid}/reject")
    def reject(pid:str,body:Reject,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return p.decide(conn,actor(conn,request,True),path_id(pid),body.expected_digest,
                            request.state.request_id,approve=False,reason=body.reason)
    return r
