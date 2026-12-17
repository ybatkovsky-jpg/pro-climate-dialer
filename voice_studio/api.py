"""Authentication endpoints and shared request helpers for the offline API."""
import re
import time
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from . import auth

PREFIX = "/studio/api/v1"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class LoginRequest(StrictModel):
    login: str = Field(min_length=3, max_length=64, pattern=r"^[a-z0-9][a-z0-9_.-]{2,63}$")
    password: str = Field(min_length=12, max_length=128)


def authenticated(store, request, *, mutation=False):
    try:
        with store.connection() as conn:
            user = auth.principal(conn, request, mutation=mutation)
    except HTTPException as exc:
        if mutation and exc.status_code == 403 and exc.detail == "csrf_failed":
            # Record denial independently of the rejected business transaction.
            # Never persist header/cookie values, body, origin or tokens.
            with store.connection(write=True) as conn:
                user = auth.principal(conn, request)
                auth.audit(conn, request.state.request_id, "csrf", "denied",
                           actor_id=user["user_id"])
        raise
    if mutation:
        auth.rate_mutation(store, user, request.state.request_id)
    return user


def auth_router(store):
    router = APIRouter(prefix=PREFIX)

    @router.post("/auth/login")
    def login(body: LoginRequest, request: Request, response: Response):
        token, csrf = auth.login(store, request, body.login, body.password)
        auth.set_cookies(response, token, csrf)
        return {"status": "authenticated"}

    @router.post("/auth/logout")
    def logout(request: Request, response: Response):
        authenticated(store, request, mutation=True)
        with store.connection(write=True) as conn:
            user = auth.principal(conn, request, mutation=True)
            conn.execute("UPDATE sessions SET revoked_at=? WHERE token_hash=?",
                         (int(time.time()), user["token_hash"]))
            auth.audit(conn, request.state.request_id, "logout", "success", actor_id=user["user_id"])
        auth.clear_cookies(response)
        return {"status": "logged_out"}

    @router.post("/auth/rotate")
    def rotate(request: Request, response: Response):
        authenticated(store, request, mutation=True)
        with store.connection(write=True) as conn:
            user = auth.principal(conn, request, mutation=True)
            token, csrf = auth.issue(conn, user["user_id"], int(time.time()))
            auth.audit(conn, request.state.request_id, "session_rotate", "success",
                       actor_id=user["user_id"])
        auth.set_cookies(response, token, csrf)
        return {"status": "rotated"}

    @router.get("/me")
    def me(request: Request):
        with store.connection() as conn:
            user = auth.principal(conn, request)
            return {"id": user["user_id"], "login": user["login"],
                    "expires_at": user["expires_at"]}

    @router.get("/organizations")
    def organizations(request: Request):
        with store.connection() as conn:
            user = auth.principal(conn, request)
            return {"items": auth.organizations(conn, user["user_id"])}

    return router


# Scenario API: no publish, audio upload, telephony or simulation execution.
from fastapi import Query
from pydantic import field_validator
from .graph import Graph, UUIDText, Digest, Revision, normalized_text, canonical_uuid, validate_graph
from . import repositories as repo


class ScenarioCreate(StrictModel):
    org_id: UUIDText
    name: str = Field(min_length=1, max_length=200)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value):
        return normalized_text(value).strip()


class ProfileCreate(StrictModel):
    org_id: UUIDText
    label: str = Field(min_length=1, max_length=200)

    @field_validator("label")
    @classmethod
    def normalize_label(cls, value):
        return normalized_text(value).strip()


class DraftPatch(StrictModel):
    expected_revision: Revision
    graph: Graph


class SnapshotRequest(StrictModel):
    expected_revision: Revision
    expected_digest: Digest


class ApprovalRequest(StrictModel):
    expected_digest: Digest


def path_id(value):
    try:
        return canonical_uuid(value)
    except ValueError:
        raise HTTPException(404, "not_found") from None


def scenario_router(store):
    router = APIRouter(prefix=PREFIX)

    @router.get("/voice-profiles")
    def profiles(request: Request, org_id: str, limit: int = Query(100, ge=1, le=200),
                 offset: int = Query(0, ge=0, le=100000)):
        with store.connection() as conn:
            user = auth.principal(conn, request)
            return {"items": repo.list_voice_profiles(conn, user["user_id"], path_id(org_id),
                                                      limit, offset)}

    @router.post("/voice-profiles", status_code=201)
    def create_profile(body: ProfileCreate, request: Request):
        authenticated(store, request, mutation=True)
        with store.connection(write=True) as conn:
            user = auth.principal(conn, request, mutation=True)
            row = repo.create_voice_profile(conn, user["user_id"], body.org_id, body.label,
                                            request.state.request_id)
            return repo.profile_result(row)

    @router.get("/scenarios/{scenario_id}/versions")
    def versions(scenario_id: str, request: Request, limit: int = Query(50, ge=1, le=100),
                 offset: int = Query(0, ge=0, le=100000)):
        with store.connection() as conn:
            user = auth.principal(conn, request)
            return {"items": repo.list_versions(conn, user["user_id"], path_id(scenario_id),
                                                limit, offset)}

    @router.get("/scenarios")
    def list_items(request: Request, org_id: str, limit: int = Query(50, ge=1, le=200),
                   offset: int = Query(0, ge=0, le=100000)):
        with store.connection() as conn:
            user = auth.principal(conn, request)
            return {"items": repo.list_scenarios(conn, user["user_id"], path_id(org_id),
                                                 limit, offset)}

    @router.post("/scenarios", status_code=201)
    def create(body: ScenarioCreate, request: Request):
        authenticated(store, request, mutation=True)
        with store.connection(write=True) as conn:
            user = auth.principal(conn, request, mutation=True)
            return repo.create_scenario(conn, user["user_id"], body.org_id, body.name,
                                        request.state.request_id)

    @router.get("/scenarios/{scenario_id}")
    def detail(scenario_id: str, request: Request):
        with store.connection() as conn:
            user = auth.principal(conn, request)
            row = repo.scoped_scenario(conn, user["user_id"], path_id(scenario_id))
            return repo.draft_result(row, repo.get_draft(conn, row))

    @router.patch("/scenarios/{scenario_id}/draft")
    def patch(scenario_id: str, body: DraftPatch, request: Request):
        authenticated(store, request, mutation=True)
        with store.connection(write=True) as conn:
            user = auth.principal(conn, request, mutation=True)
            return repo.update_draft(conn, user["user_id"], path_id(scenario_id),
                                     body.expected_revision, body.graph, request.state.request_id)

    @router.post("/scenarios/{scenario_id}/validate")
    def validate(scenario_id: str, request: Request):
        authenticated(store, request, mutation=True)
        with store.connection() as conn:
            user = auth.principal(conn, request, mutation=True)
            row = repo.scoped_scenario(conn, user["user_id"], path_id(scenario_id))
            graph = repo.get_draft(conn, row)
            issues = validate_graph(graph)
            return {"revision": graph.revision, "valid": not issues, "issues": issues}

    @router.post("/scenarios/{scenario_id}/versions", status_code=201)
    def snapshot(scenario_id: str, body: SnapshotRequest, request: Request):
        authenticated(store, request, mutation=True)
        with store.connection(write=True) as conn:
            user = auth.principal(conn, request, mutation=True)
            return repo.snapshot_version(conn, user["user_id"], path_id(scenario_id),
                                         body.expected_revision, body.expected_digest,
                                         request.state.request_id)

    @router.post("/versions/{version_id}/approve")
    def approve(version_id: str, body: ApprovalRequest, request: Request):
        authenticated(store, request, mutation=True)
        with store.connection(write=True) as conn:
            user = auth.principal(conn, request, mutation=True)
            return repo.approve_version(conn, user["user_id"], path_id(version_id),
                                        body.expected_digest, request.state.request_id)

    @router.get("/versions/{version_id}/prompt")
    def prompt(version_id: str, request: Request):
        """Return a deterministic prompt compiled from an approved version."""
        from .prompt_compiler import compile_prompt

        with store.connection() as conn:
            user = auth.principal(conn, request)
            row = repo.scoped_version(conn, user["user_id"], path_id(version_id),
                                      {"owner", "admin", "manager"})
            if row["state"] != "text_approved":
                raise HTTPException(409, "invalid_state")
            graph = repo.verify_version(conn, row)
            scenario = repo.scoped_scenario(conn, user["user_id"], row["scenario_id"])
            payload = compile_prompt(
                graph,
                scenario_name=scenario["name"],
                version=row["version"],
                expected_digest=row["graph_digest"],
            )
            return {
                "version_id": row["id"],
                "scenario_id": row["scenario_id"],
                "scenario_name": scenario["name"],
                "version": row["version"],
                "revision": row["draft_revision"],
                "state": row["state"],
                "graph_digest": row["graph_digest"],
                "text_digest": row["text_digest"],
                "prompt": payload["prompt"],
                "prompt_sha256": payload["prompt_sha256"],
            }

    return router
