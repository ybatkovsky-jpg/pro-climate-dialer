"""D02 security contracts; all credentials/numbers are synthetic, no live services."""
import json
import os
import re
import stat
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import aiohttp
import pytest
from fastapi.routing import APIRoute

from core import private_storage, secret_config
from middleware import api, auth

KEY = "offline-d02-header-key"
PHONE = "79000000042"
TOKEN = "offline-d02-private-token"
TRANSCRIPT = "offline-d02-private-transcript"
UID = "00000000-0000-4000-8000-000000000042"
HEADERS = {"X-API-Key": KEY}
ROOT = Path(__file__).resolve().parents[2]

# Deliberately explicit inventory: a new mutating endpoint must be reviewed.
MUTATIONS = (
    "/api/call/start", "/api/call/stop", "/api/call/reconcile/{session_uuid}",
    "/api/queue/add", "/api/queue/callback", "/api/queue/resume",
    "/api/message/send", "/api/crm/outbox/dispatch",
    "/api/crm/outbox/{session_uuid}/reconcile",
    "/api/crm/recordings/{session_uuid}/dispatch",
    "/api/crm/recordings/{session_uuid}/reconcile",
    "/b24/install", "/b24/handler", "/webhook/whatcrm",
)


@pytest.fixture(autouse=True)
def configured_key(monkeypatch):
    monkeypatch.setattr(auth, "API_KEY", KEY)


def test_mutating_route_inventory_and_strict_models():
    actual = {(m, r.path) for r in api.router.routes if isinstance(r, APIRoute)
              for m in r.methods if m in {"POST", "PUT", "PATCH", "DELETE"}}
    assert actual == {("POST", p) for p in MUTATIONS}
    from pydantic import BaseModel
    models = [m for m in vars(api).values() if isinstance(m, type)
              and issubclass(m, BaseModel) and m.__module__ == api.__name__]
    assert models
    for model in models:
        assert model.model_config.get("extra") == "forbid", model.__name__


@pytest.mark.asyncio
@pytest.mark.parametrize("path", MUTATIONS)
async def test_every_mutation_requires_header_before_parsing(api_client, path):
    path = path.replace("{session_uuid}", UID)
    # Malformed JSON demonstrates that auth precedes body parsing. No external
    # service or repository is initialized by these unauthorized requests.
    for headers in ({}, {"X-API-Key": ""}, {"X-API-Key": "wrong"}):
        response = await api_client.post(path, headers={**headers, "Content-Type": "application/json"},
                                         content=b"{invalid")
        assert response.status_code == 401, (path, response.text)
    for headers in ({}, HEADERS):
        response = await api_client.post(path, params={"api_key": KEY}, headers=headers)
        assert response.status_code == 401
        assert KEY not in response.text


@pytest.mark.asyncio
async def test_empty_configured_key_never_authenticates(api_client, monkeypatch):
    monkeypatch.setattr(auth, "API_KEY", "")
    assert not auth.verify_api_key("")
    response = await api_client.post("/api/call/stop", headers={"X-API-Key": ""})
    assert response.status_code == 401


def test_constant_time_comparison_is_used(monkeypatch):
    original = auth.hmac.compare_digest
    spy = Mock(wraps=original)
    monkeypatch.setattr(auth.hmac, "compare_digest", spy)
    assert auth.verify_api_key(KEY)
    assert not auth.verify_api_key(KEY + "x")
    assert spy.call_count == 2
    for call in spy.call_args_list:
        assert call.args[1] == KEY.encode("utf-8")


BODIES = (
    ("/api/call/start", {"phone": PHONE}),
    ("/api/queue/add", {"phones": [PHONE]}),
    ("/api/queue/callback", {"phone": PHONE}),
    ("/api/message/send", {"phone": PHONE, "text": TRANSCRIPT}),
    (f"/api/crm/outbox/{UID}/reconcile", {"operation": "comment", "remote_id": "1"}),
    (f"/api/crm/recordings/{UID}/dispatch", {"storage_id": "1"}),
    (f"/api/crm/recordings/{UID}/reconcile", {"remote_id": "1"}),
    ("/b24/install", {"AUTH_ID": TOKEN, "REFRESH_ID": TOKEN, "DOMAIN": "test.bitrix24.ru"}),
    ("/b24/handler", {"event": "UNKNOWN_EVENT"}),
    ("/webhook/whatcrm", {"event": "message.received", "data": {"sender_phone": PHONE, "text": TRANSCRIPT}}),
)


@pytest.mark.asyncio
@pytest.mark.parametrize("path,body", BODIES)
async def test_extra_fields_rejected_without_echo(api_client, path, body):
    response = await api_client.post(path, headers=HEADERS, json={**body, "unexpected": TOKEN})
    assert response.status_code == 422, (path, response.text)
    assert response.json() == {"detail": "invalid request"}
    for marker in (TOKEN, PHONE, TRANSCRIPT, KEY):
        assert marker not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("path,body", (
    ("/api/call/start", {"phone": "123"}),
    ("/api/call/start", {"phone": PHONE, "scenario": "a" * 65}),
    ("/api/call/start", {"phone": PHONE, "deal_id": True}),
    ("/api/queue/add", {"phones": []}),
    ("/api/queue/add", {"phones": [PHONE] * 101}),
    ("/api/queue/add", {"phones": [PHONE], "priority": 101}),
    ("/api/queue/callback", {"phone": PHONE, "hours": -1}),
    ("/api/message/send", {"phone": PHONE, "text": "x" * 4097}),
    ("/api/message/send", {"phone": PHONE, "text": TOKEN, "channel": "invalid"}),
    ("/api/crm/outbox/not-a-uuid/reconcile", {"operation": "comment", "remote_id": "1"}),
    (f"/api/crm/recordings/{UID}/dispatch", {"storage_id": "-1"}),
    (f"/api/crm/recordings/{UID}/reconcile", {"remote_id": "1" * 17}),
    ("/b24/install", {"AUTH_ID": TOKEN, "REFRESH_ID": TOKEN, "DOMAIN": "external.invalid"}),
    ("/b24/install", {"AUTH_ID": "", "REFRESH_ID": TOKEN, "DOMAIN": "test.bitrix24.ru"}),
    ("/b24/handler", {"event": "onAppInstall"}),
    ("/b24/handler", {"event": "onCrmDealUpdate", "data": {"data": {"FIELDS": {"ID": "-1"}}}}),
    ("/b24/handler", {"event": "onCrmDealUpdate", "data": {"data": {"FIELDS": {"ID": "1", "extra": TOKEN}}}}),
    ("/webhook/whatcrm", {"event": "message.received"}),
    ("/webhook/whatcrm", {"event": "message.received", "data": {"sender_phone": "bad", "text": TOKEN}}),
    ("/webhook/whatcrm", {"event": "message.received", "data": {"sender_phone": PHONE, "text": TOKEN, "extra": TOKEN}}),
))
async def test_bad_inputs_fail_before_side_effects(api_client, monkeypatch, path, body):
    calls = Mock(side_effect=AssertionError("invalid request reached downstream"))
    install = Mock(side_effect=AssertionError("invalid installation reached downstream"))
    event = AsyncMock(side_effect=AssertionError("invalid event reached downstream"))
    message = Mock(side_effect=AssertionError("invalid message reached downstream"))
    monkeypatch.setattr(api, "check_contact_allowed", calls)
    monkeypatch.setattr(api.bitrix_client, "handle_install", install)
    monkeypatch.setattr(api.bitrix_client, "handle_event", event)
    monkeypatch.setattr(api.whatcrm_client, "handle_webhook", message)
    response = await api_client.post(path, headers=HEADERS, json=body)
    assert response.status_code == 422, (path, response.text)
    for marker in (TOKEN, PHONE, TRANSCRIPT, KEY):
        assert marker not in response.text
    calls.assert_not_called()
    install.assert_not_called()
    event.assert_not_awaited()
    message.assert_not_called()


@pytest.mark.asyncio
async def test_old_install_get_is_not_an_oauth_entry_point(api_client, monkeypatch):
    install = Mock(side_effect=AssertionError("GET must not install"))
    monkeypatch.setattr(api.bitrix_client, "handle_install", install)
    response = await api_client.get("/b24/install", headers=HEADERS)
    assert response.status_code == 405
    install.assert_not_called()


def test_token_storage_and_artifacts_are_private(tmp_path):
    from scripts.staging_smoke import persist_session
    path = tmp_path / "private" / "tokens.json"
    store = auth.B24TokenManager(str(path))
    old = auth.B24Tokens(access_token=TOKEN, refresh_token="offline-refresh-token",
                         expires_at=time.time() + 60, domain="test.bitrix24.ru")
    store.save_tokens(old)
    assert store.load_tokens() == old
    new = auth.B24Tokens(access_token="replacement-token", refresh_token="replacement-refresh",
                         expires_at=time.time() + 120, domain="test.bitrix24.ru")
    store.save_tokens(new)
    assert store.load_tokens() == new
    artifact = path.parent / "session.json"
    report = path.parent / "report.json"
    persist_session(artifact, UID)
    private_storage.write_json(report, {"status": "unconfirmed"})
    assert private_storage.read_json(artifact) == {"session_uuid": UID}
    with pytest.raises(FileExistsError):
        persist_session(artifact, str(uuid4()))
    if os.name == "posix":
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        for item in (path, artifact, report):
            assert stat.S_IMODE(item.stat().st_mode) == 0o600
        path.chmod(0o644)
        assert store.load_tokens() is None
        with pytest.raises(PermissionError):
            store.save_tokens(old)
        path.chmod(0o600)
        assert store.load_tokens() == new


def test_token_and_db_reject_symlink_paths(tmp_path, monkeypatch):
    path = tmp_path / "tokens.json"
    private_storage.write_json(path, {"access_token": TOKEN})
    link = tmp_path / "link.json"
    if os.name == "posix":
        link.symlink_to(path)
    else:
        # NTFS symlink creation requires special privilege on some runners;
        # exercise the refusal predicate without bypassing the production check.
        original = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda self: self == link or original(self))
    store = auth.B24TokenManager(str(link))
    assert store.load_tokens() is None
    with pytest.raises(PermissionError):
        store.save_tokens(auth.B24Tokens(access_token="replacement"))
    with pytest.raises(PermissionError):
        private_storage.private_database(link, create=True)
    assert private_storage.read_json(path) == {"access_token": TOKEN}


def test_hardlinked_secret_is_rejected(tmp_path):
    original = tmp_path / "original.json"
    private_storage.write_json(original, {"access_token": TOKEN})
    alias = tmp_path / "alias.json"
    os.link(original, alias)
    with pytest.raises(PermissionError):
        private_storage.read_json(alias)
    with pytest.raises(PermissionError):
        private_storage.write_json(alias, {"access_token": "replacement"}, replace=True)
    assert original.read_text(encoding="utf-8").find(TOKEN) >= 0


def test_database_and_recording_modes(tmp_path):
    from middleware.models import init_db
    from middleware.database import get_connection
    from core.recording_validation import prepare_recording
    db = tmp_path / "state" / "db.sqlite"
    init_db(str(db))
    with get_connection(str(db)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        if os.name == "posix":
            assert stat.S_IMODE(db.parent.stat().st_mode) == 0o700
            for suffix in ("", "-wal", "-shm"):
                file = Path(str(db) + suffix)
                if file.exists():
                    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    records = tmp_path / "recordings"
    if os.name == "posix":
        path = Path(prepare_recording(records, UID))
        assert stat.S_IMODE(records.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    else:
        with pytest.raises(RuntimeError, match="not applicable"):
            prepare_recording(records, UID)


@pytest.mark.asyncio
async def test_oauth_refresh_failure_does_not_log_body_or_secrets(tmp_path, monkeypatch, caplog):
    store = auth.B24TokenManager(str(tmp_path / "oauth.json"))
    store.save_tokens(auth.B24Tokens(access_token=TOKEN, refresh_token="offline-refresh-secret"))
    monkeypatch.setattr(auth, "B24_CLIENT_SECRET", "offline-oauth-client-secret")
    response = MagicMock(status=401)
    response.text = AsyncMock(return_value=f"{TOKEN} {PHONE} {TRANSCRIPT}")
    response.json = AsyncMock(side_effect=AssertionError("failure body must not be read"))
    session = MagicMock()
    session.post.return_value.__aenter__.return_value = response
    manager = MagicMock()
    manager.__aenter__.return_value = session
    monkeypatch.setattr(aiohttp, "ClientSession", Mock(return_value=manager))
    caplog.set_level("INFO")
    assert await store.refresh_tokens() is None
    response.text.assert_not_awaited()
    response.json.assert_not_awaited()
    _, kwargs = session.post.call_args
    assert kwargs["allow_redirects"] is False
    assert "params" not in kwargs
    assert "HTTP 401" in caplog.text
    for marker in (TOKEN, PHONE, TRANSCRIPT, KEY, "offline-refresh-secret", "offline-oauth-client-secret"):
        assert marker not in caplog.text


@pytest.mark.asyncio
async def test_valid_message_and_provider_errors_do_not_log_private_data(api_client, isolated_repos, monkeypatch, caplog):
    from core.realtime_client import YandexRealtimeClient
    from middleware.whatcrm import WhatCRMClient
    monkeypatch.setattr(api, "whatcrm_client", WhatCRMClient())
    monkeypatch.setattr(api.whatcrm_client, "send_message", AsyncMock())
    caplog.set_level("DEBUG")
    text = "Больше не звоните " + TRANSCRIPT + " " + TOKEN
    response = await api_client.post("/webhook/whatcrm", headers=HEADERS, json={
        "event": "message.received", "data": {"sender_phone": PHONE, "text": text}})
    assert response.status_code == 200 and response.json()["requires_review"] is True
    api.whatcrm_client.send_message.assert_not_awaited()
    realtime = YandexRealtimeClient()
    error = AsyncMock()
    realtime.on_error(error)
    await realtime._handle_text_message(TOKEN + " " + PHONE)
    await realtime._handle_text_message(json.dumps({"type": "error", "data": {"message": text}}))
    error.assert_awaited_once_with("yandex_error")
    assert "Incoming message: intent=" in caplog.text and "Yandex API error" in caplog.text
    for marker in (TOKEN, PHONE, TRANSCRIPT, KEY):
        assert marker not in caplog.text


@pytest.mark.parametrize("host", ["0.0.0.0", "192.0.2.1", "localhost", "::", "example.invalid"])
def test_esl_rejects_non_numeric_loopback(host, monkeypatch):
    from core.legacy_esl import LegacyESLClient
    monkeypatch.setenv("ESL_HOST", host)
    with pytest.raises(ValueError, match="loopback"):
        secret_config.validate_middleware_startup()
    with pytest.raises(ValueError, match="loopback"):
        LegacyESLClient(host, 8021, TOKEN)


@pytest.mark.asyncio
async def test_middleware_esl_rejects_non_loopback_before_connect(monkeypatch):
    from core import esl_client as module
    monkeypatch.setattr(module, "ESL_HOST", "192.0.2.1")
    monkeypatch.setattr(module, "ESL_PASSWORD", TOKEN)
    connect = AsyncMock(side_effect=AssertionError("external ESL connection"))
    monkeypatch.setattr(module.asyncio, "open_connection", connect)
    with pytest.raises(ValueError, match="loopback"):
        await module.ESLClient()._handshake()
    connect.assert_not_awaited()


@pytest.mark.asyncio
async def test_media_websocket_listens_only_on_loopback():
    from core.freeswitch_media import MediaBridge
    bridge = MediaBridge(Mock(), UID)
    try:
        await bridge.listen()
        addresses = [sock.getsockname()[0] for site in bridge._runner.sites for sock in site._server.sockets]
        assert addresses == ["127.0.0.1"]
        async with aiohttp.ClientSession() as session:
            with pytest.raises(aiohttp.WSServerHandshakeError) as err:
                await session.ws_connect(f"ws://127.0.0.1:{bridge.port}/media/{UID}")
            assert err.value.status == 403
    finally:
        await bridge.close(terminal_confirmed=True)


def test_example_configuration_has_no_secrets_and_fails_preflight(monkeypatch):
    from dotenv import dotenv_values
    values = dotenv_values(ROOT / ".env.example")
    for key in ("ESL_PASSWORD", "API_KEY", "YANDEX_API_KEY", "B24_CLIENT_SECRET", "WHATCRM_API_TOKEN",
                "YC_REALTIME_API_KEY", "MP_CATALOG_SERVICE_TOKEN", "PROKLIMAT_API_TOKEN"):
        assert key in values and values[key] == ""
    for key in ("STAGING_SMOKE_CRM_PORTAL", "STAGING_SMOKE_CRM_DEAL_ID", "STATE", "ARTIFACT", "REPORT", "CDR_JSON"):
        assert key in values
    for key in ("ESL_HOST", "ESL_PASSWORD", "API_KEY", "YANDEX_API_KEY"):
        monkeypatch.setenv(key, values[key])
    with pytest.raises(RuntimeError, match="ESL_PASSWORD"):
        secret_config.validate_middleware_startup()


def test_direct_dependencies_are_exact_and_do_not_contain_credentials():
    for name in ("requirements.txt", "requirements-voice-lab.txt", "requirements-test.txt"):
        for raw in (ROOT / name).read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line == "-r requirements.txt":
                continue
            assert re.fullmatch(r"[A-Za-z0-9_.-]+(?:\[[A-Za-z0-9_,.-]+\])?==[0-9][A-Za-z0-9_.+-]*", line), name


def test_report_and_session_artifact_do_not_echo_untrusted_fields(tmp_path):
    from scripts import staging_smoke
    observed = {"termination_cause": TOKEN + PHONE, "turns": TRANSCRIPT,
                "barge_in": PHONE, "transcript": TRANSCRIPT, "api_key": KEY,
                "phone": PHONE, "provider_error": TOKEN}
    result = staging_smoke.report(None, None, observed, failed=True)
    assert len(result) == 9
    assert result["termination_cause"] == "unconfirmed"
    assert result["cost_per_minute_rub"] is None
    assert result["bitrix24_status"] == "unconfirmed"
    artifact = tmp_path / "session.json"
    staging_smoke.persist_session(artifact, UID)
    assert private_storage.read_json(artifact) == {"session_uuid": UID}
    for marker in (TOKEN, PHONE, TRANSCRIPT, KEY):
        assert marker not in json.dumps(result) and marker not in artifact.read_text(encoding="utf-8")
