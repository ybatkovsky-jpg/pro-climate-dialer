"""Standalone offline Studio application. Never starts telephony services."""
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .storage import StudioDB


def create_app(db=None):
    store = db if db is not None else StudioDB.from_env()

    @asynccontextmanager
    async def lifespan(app):
        # Initialization/migration is an explicit operator CLI action.
        with store.connection():
            pass
        yield

    app = FastAPI(title="Voice Scenario Studio", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.get("/studio/api/v1/health")
    def health():
        with store.connection():
            pass
        return {"status": "ok", "mode": "offline"}

    return app


def main():
    import uvicorn
    uvicorn.run(create_app(), host="127.0.0.1", port=8081,
                proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
