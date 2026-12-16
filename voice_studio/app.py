"""Standalone offline Studio application. Never starts telephony services."""
from contextlib import asynccontextmanager
import sqlite3
import logging
import re
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .api import auth_router, scenario_router
from .storage import StudioDB
from .generation import configured_provider
from .generation_api import generation_router
from .knowledge_api import knowledge_router
from .recording_api import recording_router
from .simulation_api import simulation_router
from .campaign_api import campaign_router
from .experiment_api import experiment_router
from .experience_api import experience_router
from .proposal_api import proposal_router
from .crm_api import crm_router
from .pcm_assets import PCMStore
from .audio_formats import MAX_BYTES as MAX_AUDIO_BODY

LOG = logging.getLogger(__name__)
MAX_BODY = 1024 * 1024
# API responses never render a document or load external resources. UI CSP is
# configured separately at the frontend serving boundary.
API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
LOCAL_HOST = re.compile(r"(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?", re.ASCII)
ERROR_CODES = {
    "unauthenticated", "invalid_credentials", "csrf_failed", "forbidden",
    "not_found", "rate_limited", "invalid_request", "revision_conflict",
    "digest_conflict", "invalid_state", "idempotency_conflict", "generation_invalid", "generation_timeout", "generation_provider_failed", "knowledge_invalid", "knowledge_not_approved", "knowledge_superseded", "audio_invalid", "audio_too_large", "audio_timeout", "audio_quota", "consent_required", "missing_clip", "changed_clip", "decoder_unavailable",
}


def error(request, status, code):
    return JSONResponse(status_code=status, content={
        "code": code, "request_id": request.state.request_id})


def create_app(db=None, *, generation_provider=None, generation_timeout=30):
    store = db if db is not None else StudioDB.from_env()

    @asynccontextmanager
    async def lifespan(app):
        # Initialization/migration is an explicit operator CLI action.
        with store.connection(write=True) as conn:
            PCMStore(store).recover(conn)
        yield

    app = FastAPI(title="Voice Scenario Studio", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def request_boundary(request: Request, call_next):
        request.state.request_id = str(uuid4())
        # Reject unbounded/chunked request bodies in this JSON-only slice.
        # The production ASGI server enforces Content-Length framing.
        is_audio = request.method == "POST" and request.url.path == "/studio/api/v1/audio/assets"
        maximum = MAX_AUDIO_BODY if is_audio else MAX_BODY
        lengths = request.headers.getlist("content-length")
        hosts = request.headers.getlist("host")
        if len(hosts) != 1 or not LOCAL_HOST.fullmatch(hosts[0]):
            response = error(request, 400, "invalid_request")
        elif (len(lengths) > 1 or request.headers.get("transfer-encoding")
                or (lengths and (not lengths[0].isascii() or not lengths[0].isdigit()
                                or len(lengths[0]) > 10))):
            response = error(request, 400, "invalid_request")
        elif lengths and int(lengths[0]) > maximum:
            response = error(request, 413, "audio_too_large" if is_audio else "body_too_large")
        elif request.method in {"POST", "PUT", "PATCH", "DELETE"} and not lengths:
            response = error(request, 400, "length_required")
        else:
            try:
                response = await call_next(request)
            except (sqlite3.Error, PermissionError, RuntimeError) as exc:
                # No exception message, paths, request body or credentials in logs.
                LOG.warning("Studio storage unavailable: request_id=%s exception=%s sqlite_code=%s",
                            request.state.request_id, type(exc).__name__, getattr(exc, "sqlite_errorcode", None))
                response = error(request, 503, "storage_unavailable")
            except Exception:
                response = error(request, 500, "internal_error")
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = API_CSP
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return error(request, 422, "invalid_request")

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, exc):
        code = exc.detail if isinstance(exc.detail, str) and exc.detail in ERROR_CODES else {
            404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "request_failed")
        response = error(request, exc.status_code, code)
        # Preserve protocol metadata without forwarding arbitrary exception headers.
        if exc.status_code == 405 and exc.headers and "Allow" in exc.headers:
            response.headers["Allow"] = exc.headers["Allow"]
        return response

    @app.get("/studio/api/v1/health")
    def health():
        with store.connection():
            pass
        return {"status": "ok", "mode": "offline"}

    app.include_router(auth_router(store))
    app.include_router(knowledge_router(store))
    app.include_router(recording_router(store))
    app.include_router(simulation_router(store))
    app.include_router(campaign_router(store))
    app.include_router(experiment_router(store))
    app.include_router(experience_router(store))
    app.include_router(proposal_router(store))
    app.include_router(crm_router(store))
    app.include_router(scenario_router(store))
    app.include_router(generation_router(store, generation_provider if generation_provider is not None
                                         else configured_provider(), timeout=generation_timeout))
    return app


def main():
    import uvicorn
    uvicorn.run(create_app(), host="127.0.0.1", port=8081,
                proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
