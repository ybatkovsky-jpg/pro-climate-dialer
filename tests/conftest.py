"""Shared fixtures used by current offline integration and E2E tests."""
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio

import middleware.database as database
import middleware.bitrix as bitrix
from middleware.auth import B24TokenManager, B24Tokens
from middleware.models import init_db


@pytest.fixture
def isolated_repos(tmp_path, monkeypatch):
    """Real repositories, disposable SQLite; never touch the configured DB."""
    path = str(tmp_path / "integration.sqlite")
    init_db(path)
    monkeypatch.setattr(database, "DB_PATH", path)
    return SimpleNamespace(
        calls=database.CallRepository(),
        deals=database.DealRepository(),
        messages=database.MessageRepository(),
        path=path,
    )


@pytest.fixture
def crm_transport(tmp_path, monkeypatch):
    """Real Bitrix client and token storage, mocked external HTTP only."""
    store = B24TokenManager(str(tmp_path / "tokens.json"))
    store.save_tokens(B24Tokens(
        access_token="offline-access", refresh_token="offline-refresh",
        expires_at=time.time() + 3600, domain="test.bitrix24.ru",
    ))
    monkeypatch.setattr(bitrix, "b24_token_manager", store)
    client = bitrix.Bitrix24Client()
    response = MagicMock()
    response.status = 200
    response.json = AsyncMock(return_value={"result": True})
    session = MagicMock()
    session.closed = False
    session.post.return_value.__aenter__.return_value = response
    client._session = session
    return SimpleNamespace(client=client, response=response, session=session, store=store)


@pytest_asyncio.fixture
async def api_client():
    """Exercise the actual FastAPI router in process, without a network socket."""
    import httpx
    from fastapi import FastAPI
    from middleware.api import router

    app = FastAPI()
    app.include_router(router)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        yield client
