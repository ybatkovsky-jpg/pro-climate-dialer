"""Recording API. Raw bounded audio bytes; no multipart temp files."""
from datetime import date
import asyncio
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import Field, field_validator, model_validator

from . import auth, recording as rec, pcm_assets as pcm
from .api import PREFIX, StrictModel, authenticated, path_id
from .graph import UUIDText, Key, Revision, Digest, normalized_text
from . import publication
from .audio_formats import MAX_BYTES


class Consent(StrictModel):
    dictor_id: UUIDText
    expected_version: Revision
    reference: str=Field(min_length=1,max_length=300)
    signed_on: str=Field(max_length=10)
    expires_on: str=Field(max_length=10)
    confirmed: bool

    @field_validator("reference")
    @classmethod
    def clean(cls,v):
        return normalized_text(v.strip())

    @model_validator(mode="after")
    def dates(self):
        signed,expires=date.fromisoformat(self.signed_on),date.fromisoformat(self.expires_on)
        if (signed.isoformat()!=self.signed_on or expires.isoformat()!=self.expires_on
                or not signed<=date.today()<=expires or not self.confirmed):
            raise ValueError("invalid consent evidence")
        return self


class Revoke(StrictModel):
    expected_version: Revision


class Assignment(StrictModel):
    version_id: UUIDText
    utterance_id: Key
    dictor_id: UUIDText


class PublishOffline(StrictModel):
    expected_digest: Digest
    expected_manifest_digest: Digest


def recording_router(store):
    r=APIRouter(prefix=PREFIX)
    files=pcm.PCMStore(store)
    slots=asyncio.Semaphore(2)

    @r.get("/recording/people")
    def people(request: Request,org_id: str,limit: int=Query(100,ge=1,le=200),offset: int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            org=path_id(org_id)
            auth.membership(conn,actor,org,roles=rec.LEADERS)
            return {"items":[dict(x) for x in conn.execute("""SELECT u.id,u.login,m.role FROM memberships m
                JOIN users u ON u.id=m.user_id WHERE m.org_id=? AND m.enabled=1 AND u.enabled=1
                AND m.role IN ('owner','admin','dictor') ORDER BY u.login LIMIT ? OFFSET ?""",(org,limit,offset))]}

    @r.get("/recording/versions")
    def versions(request: Request,org_id: str,limit: int=Query(20,ge=1,le=50),offset: int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            org=path_id(org_id)
            auth.membership(conn,actor,org,roles=rec.LEADERS)
            rows=conn.execute("""SELECT v.id,v.version,v.voice_profile_id,s.name FROM scenario_versions v
                JOIN scenarios s ON s.org_id=v.org_id AND s.id=v.scenario_id
                WHERE v.org_id=? AND v.state='text_approved' ORDER BY v.created_at DESC,v.id LIMIT ? OFFSET ?""",
                (org,limit,offset)).fetchall()
            return {"items":[dict(x) for x in rows]}

    @r.get("/recording/versions/{version_id}/utterances")
    def utterances(version_id: str,request: Request):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            v=rec.approved_version(conn,actor,path_id(version_id))
            return {"items":[dict(x) for x in conn.execute("""SELECT id,text,text_digest FROM utterances
                WHERE org_id=? AND version_id=? ORDER BY id""",(v["org_id"],v["id"]))]}

    @r.get("/recording/profiles/{profile_id}/consent")
    def consent(profile_id: str,request: Request,org_id: str):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            org=path_id(org_id)
            auth.membership(conn,actor,org,roles=rec.LEADERS)
            return rec.consent_view(conn,org,path_id(profile_id),leader=True)

    @r.post("/recording/profiles/{profile_id}/consent")
    def approve(profile_id: str,body: Consent,request: Request,org_id: str):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            actor=auth.principal(conn,request,mutation=True)["user_id"]
            return rec.approve_consent(conn,actor,path_id(org_id),path_id(profile_id),body,request.state.request_id)

    @r.post("/recording/profiles/{profile_id}/revoke")
    def revoke(profile_id: str,body: Revoke,request: Request,org_id: str):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            actor=auth.principal(conn,request,mutation=True)["user_id"]
            return rec.revoke_consent(conn,actor,path_id(org_id),path_id(profile_id),body.expected_version,request.state.request_id)

    @r.get("/recording/assignments")
    def queue(request: Request,org_id: str,limit: int=Query(20,ge=1,le=50),offset: int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            return {"items":rec.queue(conn,actor,path_id(org_id),limit,offset)}

    @r.post("/recording/assignments",status_code=201)
    def assign(body: Assignment,request: Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            actor=auth.principal(conn,request,mutation=True)["user_id"]
            return rec.create_assignment(conn,actor,body,request.state.request_id)

    @r.get("/audio/assets")
    def list_assets(request: Request,assignment_id: str,limit: int=Query(20,ge=1,le=50),offset: int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            a=rec.assignment(conn,actor,path_id(assignment_id))
            rows=conn.execute("""SELECT r.asset_id FROM recording_originals r JOIN audio_assets a
                ON a.org_id=r.org_id AND a.id=r.asset_id WHERE r.org_id=? AND r.assignment_id=?
                ORDER BY a.created_at DESC,a.id DESC LIMIT ? OFFSET ?""",(a["org_id"],a["id"],limit,offset)).fetchall()
            return {"items":[rec.asset_view(conn,actor,x["asset_id"]) for x in rows]}

    @r.post("/audio/assets",status_code=201)
    async def upload(request: Request,assignment_id: str,idempotency_key: str):
        user=authenticated(store,request,mutation=True)
        aid,key=path_id(assignment_id),path_id(idempotency_key)
        with store.connection() as conn:
            a=rec.assignment(conn,user["user_id"],aid,write=True)
            if not a["can_record"]:
                raise HTTPException(403,"consent_required")
        length=int(request.headers.get("content-length","0"))
        if length>MAX_BYTES:
            raise HTTPException(413,"audio_too_large")
        if length<1:
            raise HTTPException(422,"audio_invalid")
        if slots.locked():
            raise HTTPException(429,"rate_limited")
        async with slots:
            data=bytearray()
            try:
                async with asyncio.timeout(30):
                    async for chunk in request.stream():
                        if len(data)+len(chunk)>MAX_BYTES:
                            raise HTTPException(413,"audio_too_large")
                        data.extend(chunk)
            except TimeoutError:
                raise HTTPException(408,"audio_timeout") from None
            if len(data)!=length:
                raise HTTPException(422,"audio_invalid")
            # Reauthorize inside the write transaction after body receipt.
            with store.connection(write=True) as conn:
                actor=auth.principal(conn,request,mutation=True)["user_id"]
                return rec.upload(conn,actor,aid,key,bytes(data),files,request.state.request_id)

    @r.get("/audio/assets/{asset_id}")
    def detail(asset_id: str,request: Request):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            return rec.asset_view(conn,actor,path_id(asset_id))

    @r.get("/audio/assets/{asset_id}/original")
    def original(asset_id: str,request: Request):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            a=rec.asset_view(conn,actor,path_id(asset_id))
            data=files.read(a)
        return Response(data,media_type=a["media_type"],headers={"Content-Disposition":"inline"})

    @r.post("/audio/assets/{asset_id}/process")
    def process_asset(asset_id: str, request: Request):
        authenticated(store, request, mutation=True)
        with store.connection(write=True) as conn:
            actor=auth.principal(conn, request, mutation=True)["user_id"]
            return pcm.process(conn, actor, path_id(asset_id), files, request.state.request_id)

    @r.get("/audio/assets/{asset_id}/pcm")
    def get_pcm(asset_id: str, request: Request):
        with store.connection() as conn:
            actor=auth.principal(conn, request)["user_id"]
            a=rec.asset_view(conn, actor, path_id(asset_id))
            p=pcm.derivative(conn,a)
            if p is None:
                raise HTTPException(404,"not_found")
            files.original(a)
            data=files.read_pcm(p)
        return Response(data,media_type="application/octet-stream",headers={"Content-Disposition":"inline"})

    @r.get("/audio/assets/{asset_id}/processing")
    def processing(asset_id: str, request: Request):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            a=rec.asset_view(conn,actor,path_id(asset_id))
            p=pcm.derivative(conn,a)
            return {"original":a,"pcm":p,"qc_state":p["qc_state"] if p else "pending"}

    @r.get("/recording/versions/{version_id}/audio")
    def version_audio(version_id: str, utterance_id: str, request: Request,
                      limit: int=Query(20,ge=1,le=50),offset: int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            v=rec.approved_version(conn,actor,path_id(version_id))
            rows=conn.execute("""SELECT r.asset_id FROM recording_originals r
                JOIN recording_assignments a ON a.org_id=r.org_id AND a.id=r.assignment_id
                JOIN audio_assets o ON o.org_id=r.org_id AND o.id=r.asset_id
                WHERE a.org_id=? AND a.version_id=? AND a.utterance_id=?
                ORDER BY o.created_at DESC,o.id DESC LIMIT ? OFFSET ?""",
                (v["org_id"],v["id"],utterance_id,limit,offset)).fetchall()
            items=[]
            for row in rows:
                a=rec.asset_view(conn,actor,row["asset_id"])
                p=pcm.derivative(conn,a)
                items.append({"original":a,"pcm":p,"qc_state":p["qc_state"] if p else "pending"})
            return {"items":items}

    @r.get("/recording/versions/{version_id}/manifest")
    def get_manifest(version_id: str, request: Request):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            return pcm.manifest(conn,actor,path_id(version_id),files)

    @r.post("/recording/versions/{version_id}/prepare")
    def prepare(version_id: str, request: Request):
        authenticated(store,request,mutation=True)
        with store.connection() as conn:
            actor=auth.principal(conn,request,mutation=True)["user_id"]
            return pcm.manifest(conn,actor,path_id(version_id),files)

    @r.post("/versions/{version_id}/publish-offline")
    def publish_offline(version_id: str, body: PublishOffline, request: Request):
        authenticated(store,request,mutation=True)
        with store.connection(write=True) as conn:
            actor=auth.principal(conn,request,mutation=True)["user_id"]
            return publication.publish(conn,actor,path_id(version_id),body.expected_digest,
                body.expected_manifest_digest,files,request.state.request_id)

    @r.get("/versions/{version_id}/publication")
    def publication_detail(version_id: str, request: Request):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            return publication.read_publication(conn,actor,path_id(version_id))

    @r.get("/publications")
    def publications(request: Request,org_id: str,limit: int=Query(20,ge=1,le=50),offset: int=Query(0,ge=0,le=100000)):
        with store.connection() as conn:
            actor=auth.principal(conn,request)["user_id"]
            org=path_id(org_id)
            auth.membership(conn,actor,org,roles=rec.LEADERS)
            return {"items":[dict(x) for x in conn.execute("""SELECT p.version_id,p.graph_digest,p.manifest_digest,
                p.published_by,p.published_at,v.version,s.name FROM offline_publications p
                JOIN scenario_versions v ON v.org_id=p.org_id AND v.id=p.version_id
                JOIN scenarios s ON s.org_id=v.org_id AND s.id=v.scenario_id
                WHERE p.org_id=? ORDER BY p.published_at DESC,p.version_id LIMIT ? OFFSET ?""",(org,limit,offset))]}

    return r
