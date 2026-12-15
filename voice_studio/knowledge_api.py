"""Authenticated knowledge editing, review and approved-only selection."""
from typing import Literal
from fastapi import APIRouter, Request, Query
from . import auth, knowledge as kb
from .api import PREFIX, StrictModel, authenticated, path_id
from .graph import UUIDText, Revision, Digest


class Create(StrictModel):
    org_id: UUIDText
    card: kb.Card


class Patch(StrictModel):
    expected_revision: Revision
    card: kb.Card


class Submit(StrictModel):
    expected_revision: Revision
    expected_digest: Digest


class Approve(StrictModel):
    expected_digest: Digest


def knowledge_router(store):
    r=APIRouter(prefix=PREFIX)

    def actor(conn,request,mutation=False):
        return auth.principal(conn,request,mutation=mutation)["user_id"]

    @r.get("/knowledge/items")
    def items(request: Request,org_id: str,corpus: kb.Corpus|None=None,kind: kb.Kind|None=None,
              status: Literal["draft","submitted","approved"]|None=None,
              limit: int=Query(20,ge=1,le=50),offset: int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            return {"items":kb.list_items(conn,actor(conn,request),path_id(org_id),corpus,kind,status,limit,offset)}

    @r.get("/knowledge/approved")
    def approved(request: Request,org_id: str,limit: int=Query(20,ge=1,le=50),
                 offset: int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            return {"items":kb.approved_versions(conn,actor(conn,request),path_id(org_id),limit,offset)}

    @r.post("/knowledge/items",status_code=201)
    def create(body: Create,request: Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return kb.create(conn,actor(conn,request,True),path_id(body.org_id),body.card,request.state.request_id)

    @r.get("/knowledge/items/{item_id}")
    def detail(item_id: str,request: Request):
        with store.connection() as conn:
            return kb.detail(conn,kb.scoped(conn,actor(conn,request),path_id(item_id)))

    @r.patch("/knowledge/items/{item_id}/draft")
    def patch(item_id: str,body: Patch,request: Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return kb.patch(conn,actor(conn,request,True),path_id(item_id),body.expected_revision,body.card,request.state.request_id)

    @r.post("/knowledge/items/{item_id}/validate")
    def validate(item_id: str,request: Request):
        authenticated(store,request,mutation=True)
        with store.connection() as conn:
            item=kb.scoped(conn,actor(conn,request,True),path_id(item_id))
            row,card=kb._draft(conn,item)
            issues=kb.validate_card(card)
            return {"revision":row["revision"],"digest":row["digest"],"valid":not issues,"issues":issues}

    @r.get("/knowledge/items/{item_id}/versions")
    def versions(item_id: str,request: Request,limit: int=Query(20,ge=1,le=50),
                 offset: int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            item=kb.scoped(conn,actor(conn,request),path_id(item_id))
            rows=conn.execute("""SELECT * FROM knowledge_versions WHERE org_id=? AND item_id=?
                ORDER BY version DESC LIMIT ? OFFSET ?""",(item["org_id"],item["id"],limit,offset)).fetchall()
            return {"items":[kb._version(conn,row) for row in rows]}

    @r.post("/knowledge/items/{item_id}/versions",status_code=201)
    def submit(item_id: str,body: Submit,request: Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return kb.submit(conn,actor(conn,request,True),path_id(item_id),body.expected_revision,
                             body.expected_digest,request.state.request_id)

    @r.post("/knowledge/versions/{version_id}/approve")
    def approve(version_id: str,body: Approve,request: Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            return kb.approve(conn,actor(conn,request,True),path_id(version_id),body.expected_digest,request.state.request_id)

    return r
