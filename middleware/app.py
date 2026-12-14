"""
Middleware App — FastAPI application setup.

Creates and configures the FastAPI app with:
  - API routes
  - CORS middleware
  - Startup/shutdown events
  - Static file serving for UI
  - Template rendering for UI
"""

import asyncio
import logging
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .api import router
from .database import init_db, def_code_repo
from .queue import call_queue
from .whatcrm import whatcrm_client
from .bitrix import bitrix_client

logger = logging.getLogger(__name__)

# Paths
BASE_DIR = os.path.dirname(os.path.dirname(__file__))
UI_DIR = os.path.join(BASE_DIR, "ui")
STATIC_DIR = os.path.join(UI_DIR, "static")
TEMPLATES_DIR = os.path.join(UI_DIR, "templates")


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(
        title="Pro Climate Dialer",
        description="AI Sales Platform for Про Климат",
        version="8.0.0",
    )

    # CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Include API routes
    app.include_router(router)

    # Templates — must be created before static mount
    templates = None
    if os.path.isdir(TEMPLATES_DIR):
        templates = Jinja2Templates(directory=TEMPLATES_DIR)

    # Static files — mount AFTER templates to avoid catching all routes
    if os.path.isdir(STATIC_DIR):
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # ------------------------------------------------------------------
    # Startup
    # ------------------------------------------------------------------
    @app.on_event("startup")
    async def startup():
        from core.secret_config import validate_middleware_startup
        validate_middleware_startup()
        if os.name != "posix":
            raise RuntimeError("Live middleware requires verified POSIX permissions")
        os.umask(0o077)
        from core.recording_validation import require_private_directory
        from core.esl_client import RECORD_DIR
        require_private_directory(RECORD_DIR, create=True)
        logger.info("Pro Climate Dialer v8 starting up...")

        # Initialize database
        init_db()
        from . import crm_outbox
        crm_outbox.recover_interrupted()
        from . import crm_recording
        crm_recording.recover()
        call_queue.restore_circuit()

        # Load default DEF codes
        def_code_repo.load_defaults()

        # Load queue from DB
        call_queue.load_from_db()

        # Connect ESL
        from core.esl_client import esl_client
        from . import outbound_session, outbound_events
        outbound_events.bind(esl_client)
        esl_client.set_reconciliation_guard(lambda: outbound_session.current() is not None)
        connected = await esl_client.reconnect_idle()
        if not connected:
            logger.warning("ESL not connected — calls will not work until FreeSWITCH is available")

        logger.info("Startup complete")

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------
    @app.on_event("shutdown")
    async def shutdown():
        logger.info("Shutting down...")

        from core.esl_client import esl_client
        await esl_client.disconnect()
        await whatcrm_client.close()
        await bitrix_client.close()

        logger.info("Shutdown complete")

    # ------------------------------------------------------------------
    # UI route
    # ------------------------------------------------------------------
    from fastapi.responses import HTMLResponse

    @app.get("/", response_class=HTMLResponse)
    async def index():
        """Serve the main UI page."""
        html_path = os.path.join(TEMPLATES_DIR, "deal.html")
        if os.path.exists(html_path):
            with open(html_path, "r", encoding="utf-8") as f:
                return HTMLResponse(content=f.read())
        return HTMLResponse(content="<h1>Pro Climate Dialer v8</h1><p>UI not available</p>")

    @app.get("/deal/{deal_id}", response_class=HTMLResponse)
    async def deal_page(deal_id: int):
        """Serve the deal UI page."""
        html_path = os.path.join(TEMPLATES_DIR, "deal.html")
        if os.path.exists(html_path):
            with open(html_path, "r", encoding="utf-8") as f:
                return HTMLResponse(content=f.read())
        return HTMLResponse(content="<h1>Deal page</h1>")

    return app


# Create the app instance
app = create_app()
