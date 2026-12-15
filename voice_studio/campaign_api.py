"""F11 offline campaign HTTP API; never originates or dispatches calls."""
import json
from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field, model_validator
from . import auth, campaigns as c
from .api import PREFIX, StrictModel, authenticated, path_id
from .graph import UUIDText, Digest, Revision
from .pcm_assets import PCMStore

class Create(StrictModel):
    org_id: UUIDText
    version_id: UUIDText
    graph_digest: Digest
    manifest_digest: Digest
    draft: c.Draft

class Patch(StrictModel):
    expected_revision: Revision
    expected_digest: Digest
    draft: c.Draft

class Import(StrictModel):
    csv: str | None = Field(default=None,max_length=c.MAX_CSV_BYTES)
    contacts: list[c.Basis] | None = Field(default=None,min_length=1,max_length=c.MAX_CONTACTS)

    @model_validator(mode="after")
    def one_format(self):
        if (self.csv is None)==(self.contacts is None):
            raise ValueError("one import format required")
        return self

class Suppress(c.Suppression):
    org_id: UUIDText

def campaign_router(store):
    r=APIRouter(prefix=PREFIX)
    files=PCMStore(store)
    def actor(conn,request,mutation=False):
        return auth.principal(conn,request,mutation=mutation)["user_id"]

    @r.get("/campaigns")
    def list_campaigns(request:Request,org_id:str,limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            org=path_id(org_id)
            auth.membership(conn,actor(conn,request),org,roles=c.READERS)
            rows=conn.execute("SELECT * FROM offline_campaigns WHERE org_id=? ORDER BY created_at DESC,id LIMIT ? OFFSET ?",(org,limit,offset))
            return {"items":[c.view(x) for x in rows]}

    @r.post("/campaigns",status_code=201)
    def create(body:Create,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return c.create(conn,actor(conn,request,True),body.org_id,body.version_id,
                body.graph_digest,body.manifest_digest,body.draft,request.state.request_id)

    @r.get("/campaigns/{campaign_id}")
    def detail(campaign_id:str,request:Request):
        with store.connection() as conn:
            return c.view(c.scoped(conn,actor(conn,request),path_id(campaign_id)))

    @r.patch("/campaigns/{campaign_id}/draft")
    def patch(campaign_id:str,body:Patch,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return c.patch(conn,actor(conn,request,True),path_id(campaign_id),
                body.expected_revision,body.expected_digest,body.draft,request.state.request_id)

    @r.post("/campaigns/{campaign_id}/contacts/import")
    def import_contacts(campaign_id:str,body:Import,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            user=actor(conn,request,True)
            cid=path_id(campaign_id)
            c.scoped(conn,user,cid,c.LEADERS)
            rows=c.parse_csv(body.csv) if body.csv is not None else body.contacts
            return c.import_contacts(conn,user,cid,rows,request.state.request_id)

    @r.get("/campaigns/{campaign_id}/contacts")
    def contacts(campaign_id:str,request:Request,limit:int=Query(100,ge=1,le=200),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            row=c.scoped(conn,actor(conn,request),path_id(campaign_id))
            rows=conn.execute("SELECT basis_json FROM offline_campaign_contacts WHERE org_id=? AND campaign_id=? ORDER BY identity LIMIT ? OFFSET ?",(row["org_id"],row["id"],limit,offset))
            return {"items":[json.loads(x[0]) for x in rows]}

    @r.get("/campaign-suppressions")
    def suppressions(request:Request,org_id:str,limit:int=Query(100,ge=1,le=200),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            org=path_id(org_id)
            auth.membership(conn,actor(conn,request),org,roles=c.READERS)
            return {"items":[dict(x) for x in conn.execute(
                "SELECT * FROM offline_suppressions WHERE org_id=? ORDER BY identity LIMIT ? OFFSET ?",(org,limit,offset))]}

    @r.post("/campaign-suppressions")
    def suppress(body:Suppress,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return c.suppress(conn,actor(conn,request,True),body.org_id,body,request.state.request_id)

    @r.post("/campaigns/{campaign_id}/runs",status_code=201)
    def execute(campaign_id:str,body:c.RunRequest,request:Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return c.execute(conn,actor(conn,request,True),path_id(campaign_id),body,files,request.state.request_id)

    @r.get("/campaigns/{campaign_id}/runs")
    def runs(campaign_id:str,request:Request,limit:int=Query(20,ge=1,le=50),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            row=c.scoped(conn,actor(conn,request),path_id(campaign_id))
            return {"items":[json.loads(x[0]) for x in conn.execute(
                "SELECT result_json FROM offline_campaign_runs WHERE org_id=? AND campaign_id=? ORDER BY created_at DESC,id LIMIT ? OFFSET ?",(row["org_id"],row["id"],limit,offset))]}

    @r.get("/campaigns/{campaign_id}/assignments")
    def assignments(campaign_id:str,request:Request,limit:int=Query(100,ge=1,le=200),offset:int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            row=c.scoped(conn,actor(conn,request),path_id(campaign_id))
            return {"offline_only":True,"live_authorized":False,"items":[dict(x) for x in conn.execute(
                """SELECT a.*, EXISTS(SELECT 1 FROM offline_suppressions s WHERE s.org_id=a.org_id
                AND s.identity=a.identity) AS suppressed_now FROM offline_campaign_assignments a
                WHERE a.org_id=? AND a.campaign_id=? ORDER BY a.identity LIMIT ? OFFSET ?""",
                (row["org_id"],row["id"],limit,offset))]}
    return r
