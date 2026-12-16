"""F15 offline CRM and finance API. No external transport."""
from fastapi import APIRouter, Query, Request
from pydantic import ValidationError
from .api import PREFIX, StrictModel, authenticated, path_id
from .graph import UUIDText, Digest
from .campaigns import READERS
from . import auth, crm

class BindRequest(StrictModel):
    org_id: UUIDText
    binding: crm.Binding

class OperationRequest(StrictModel):
    org_id: UUIDText
    operation: crm.Operation

class OutcomeRequest(StrictModel):
    org_id: UUIDText
    outcome: crm.Outcome

class Scope(StrictModel):
    org_id: UUIDText

class Confirm(Scope):
    expected_digest: Digest

def crm_router(store):
    r=APIRouter(prefix=PREFIX+"/crm")
    def actor(conn,request,mutation=False):
        return auth.principal(conn,request,mutation=mutation)["user_id"]
    def read(conn,request,org_id):
        org=path_id(org_id)
        user=actor(conn,request)
        auth.membership(conn,user,org,roles=READERS)
        return org,user

    @r.get("/bindings")
    def bindings(request:Request,org_id:str,limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            org,_=read(conn,request,org_id)
            return {"items":[dict(x) for x in conn.execute(
                "SELECT * FROM offline_crm_bindings WHERE org_id=? ORDER BY created_at,id LIMIT ? OFFSET ?",(org,limit,offset))],
                "adapter":"fake","offline_only":True}

    @r.post("/bindings",status_code=201)
    def bind(body:BindRequest,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return crm.bind(conn,actor(conn,request,True),body.org_id,body.binding,request.state.request_id)

    @r.get("/operations")
    def operations(request:Request,org_id:str,limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            org,_=read(conn,request,org_id)
            return {"items":[crm.view(conn,x) for x in conn.execute(
                "SELECT * FROM offline_crm_operations WHERE org_id=? ORDER BY created_at DESC,operation_id LIMIT ? OFFSET ?",
                (org,limit,offset))],"adapter":"fake","offline_only":True}

    @r.post("/operations",status_code=201)
    def execute(body:OperationRequest,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return crm.execute(conn,actor(conn,request,True),body.org_id,body.operation,request.state.request_id)

    @r.get("/operations/{oid}")
    def detail(oid:str,org_id:str,request:Request):
        with store.connection() as conn:
            org,_=read(conn,request,org_id)
            return crm.view(conn,crm.operation(conn,org,path_id(oid)))

    @r.post("/operations/{oid}/readback")
    def readback(oid:str,body:Scope,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return crm.recover(conn,actor(conn,request,True),body.org_id,path_id(oid),request.state.request_id)

    @r.post("/operations/{oid}/retry")
    def retry(oid:str,body:Scope,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return crm.recover(conn,actor(conn,request,True),body.org_id,path_id(oid),request.state.request_id,retry=True)

    @r.post("/reconcile",status_code=201)
    def reconcile(body:OperationRequest,request:Request):
        if body.operation.kind!="reconcile":
            crm.fail()
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return crm.execute(conn,actor(conn,request,True),body.org_id,body.operation,request.state.request_id)

    @r.get("/outcomes")
    def outcomes(request:Request,org_id:str,limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            org,_=read(conn,request,org_id)
            return {"items":[crm.outcome_view(conn,x) for x in conn.execute(
                "SELECT * FROM offline_crm_outcomes WHERE org_id=? ORDER BY occurred_at DESC,operation_id LIMIT ? OFFSET ?",
                (org,limit,offset))],"offline_only":True}

    @r.post("/outcomes",status_code=201)
    def import_outcome(body:OutcomeRequest,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return crm.import_outcome(conn,actor(conn,request,True),body.org_id,body.outcome,request.state.request_id)

    @r.post("/outcomes/{oid}/confirm")
    def confirm(oid:str,body:Confirm,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return crm.confirm(conn,actor(conn,request,True),body.org_id,path_id(oid),body.expected_digest,request.state.request_id)

    @r.get("/finance/report")
    def finance(request:Request,org_id:str,campaign_id:str|None=None,experiment_id:str|None=None,
                arm:str|None=None,from_at:int|None=Query(None,ge=0,le=4102444800),
                to_at:int|None=Query(None,ge=0,le=4102444800)):
        try:
            filters=crm.FinanceFilters(campaign_id=campaign_id,experiment_id=experiment_id,arm=arm,
                                       from_at=from_at,to_at=to_at)
        except ValidationError:
            crm.fail()
        with store.connection() as conn:
            org,user=read(conn,request,org_id)
            return crm.finance(conn,user,org,filters)
    return r
