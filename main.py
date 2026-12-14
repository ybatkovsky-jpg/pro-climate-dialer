#!/usr/bin/env python3
"""
Pro Climate Dialer v8 — Main entry point.

Runs the FastAPI middleware application with uvicorn.
Also starts the call processing loop as a background task.

Usage:
  python main.py
  uvicorn main:app --host 0.0.0.0 --port 8000
"""

import asyncio
import logging
import os
import sys

import uvicorn

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

# Ensure project root is in path
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def main():
    """Start the Pro Climate Dialer v8 application."""
    from middleware.app import app

    host = os.getenv("APP_HOST", "0.0.0.0")
    port = int(os.getenv("APP_PORT", "8000"))
    workers = int(os.getenv("APP_WORKERS", "1"))  # 1 worker for 1 CPU

    logger.info("=" * 60)
    logger.info("Pro Climate Dialer v8.0")
    logger.info(f"Listening: {host}:{port}")
    logger.info(f"Workers: {workers}")
    logger.info(f"Max concurrent calls: {os.getenv('MAX_CONCURRENT_CALLS', '1')}")
    logger.info("=" * 60)

    uvicorn.run(
        "middleware.app:app",
        host=host,
        port=port,
        workers=workers,
        log_level="info",
        access_log=False,  # URLs may contain attacker-supplied secrets/PII
        reload=False,
    )


if __name__ == "__main__":
    main()
