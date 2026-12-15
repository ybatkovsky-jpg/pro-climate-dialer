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
    with store.connection() as conn:
        user = auth.principal(conn, request, mutation=mutation)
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
