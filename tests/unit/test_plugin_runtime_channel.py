"""Tests for the signed plugin control channel (no real network)."""
import json
import time

import httpx
import pytest
from fastapi import FastAPI

from plugin_runtime.client import ChannelClient
from plugin_runtime.protocol import (
    INFO_PATH,
    RPC_PATH,
    ChannelConfig,
    ChannelRemoteError,
)
from plugin_runtime.server import (
    MethodRegistry,
    create_channel_router,
    install_channel,
)
from plugin_runtime.signing import signed_headers


SECRET = "0123456789abcdef0123456789abcdef"
CALLER = ChannelConfig(node_id="studio-test", secret=SECRET, plugin="studio")


def _build_app(*, secret=SECRET, allowed_nodes=("studio-test",)):
    server_config = ChannelConfig(
        node_id="voice-test",
        secret=secret,
        plugin="voice",
        allowed_nodes=frozenset(allowed_nodes),
    )
    registry = MethodRegistry("voice")

    def add(params, context):
        return {
            "sum": params["a"] + params["b"],
            "caller": context.caller_node,
            "plugin": context.plugin,
            "method": context.method,
        }

    registry.register("add", add)
    app = FastAPI()
    app.include_router(create_channel_router(server_config, registry))
    return app


def test_signed_headers_cover_method_path_body_and_identity():
    body = b'{"plugin":"voice","method":"ping"}'
    headers = signed_headers(
        SECRET,
        "studio-test",
        "POST",
        RPC_PATH,
        body,
        timestamp=1234567890,
        nonce="fixed-nonce",
    )
    assert headers["x-pcl-node"] == "studio-test"
    assert headers["x-pcl-timestamp"] == "1234567890"
    assert headers["x-pcl-nonce"] == "fixed-nonce"
    assert len(headers["x-pcl-signature"]) == 64


def test_rpc_cli_builds_client_from_env(monkeypatch):
    import argparse
    from plugin_runtime import __main__ as cli

    seen = {}

    class FakeClient:
        @classmethod
        def from_env(cls, plugin):
            seen["caller_plugin"] = plugin
            return cls()

        async def rpc(self, plugin, method, params, *, peer=None, request_id=None):
            seen.update(plugin=plugin, method=method, params=params, peer=peer)
            return {"pong": True}

    monkeypatch.setattr(cli, "ChannelClient", FakeClient)
    args = argparse.Namespace(
        peer="voice", plugin="voice", method="ping", params="{}"
    )
    assert cli._rpc(args) == 0
    assert seen == {
        "caller_plugin": "cli",
        "plugin": "voice",
        "method": "ping",
        "params": {},
        "peer": "voice",
    }


@pytest.mark.asyncio
async def test_channel_rpc_and_info_round_trip():
    app = _build_app()
    client = ChannelClient(
        CALLER,
        {"voice": "http://voice"},
        transport=httpx.ASGITransport(app=app),
    )

    result = await client.rpc("voice", "add", {"a": 2, "b": 3})
    assert result == {
        "sum": 5,
        "caller": "studio-test",
        "plugin": "voice",
        "method": "add",
    }

    info = await client.info("voice")
    assert info["protocol"] == "1"
    assert info["node_id"] == "voice-test"
    assert info["plugin"] == "voice"
    assert info["methods"] == ["add"]


@pytest.mark.asyncio
async def test_channel_rejects_a_bad_secret():
    app = _build_app()
    client = ChannelClient(
        ChannelConfig(
            node_id="studio-test",
            secret="f" * 32,
            plugin="studio",
        ),
        {"voice": "http://voice"},
        transport=httpx.ASGITransport(app=app),
    )
    with pytest.raises(ChannelRemoteError) as caught:
        await client.rpc("voice", "add", {"a": 1, "b": 2})
    assert caught.value.code == "unauthenticated"
    assert caught.value.status_code == 401


@pytest.mark.asyncio
async def test_channel_rejects_a_disallowed_peer():
    app = _build_app(allowed_nodes=("some-other-node",))
    client = ChannelClient(
        CALLER,
        {"voice": "http://voice"},
        transport=httpx.ASGITransport(app=app),
    )
    with pytest.raises(ChannelRemoteError) as caught:
        await client.rpc("voice", "add", {"a": 1, "b": 2})
    assert caught.value.code == "forbidden"
    assert caught.value.status_code == 403


@pytest.mark.asyncio
async def test_channel_rejects_unknown_plugin_and_method():
    app = _build_app()
    client = ChannelClient(
        CALLER,
        {"voice": "http://voice", "studio": "http://studio"},
        transport=httpx.ASGITransport(app=app),
    )
    with pytest.raises(ChannelRemoteError) as unknown_plugin:
        await client.rpc("studio", "add", {"a": 1, "b": 2})
    assert unknown_plugin.value.code == "unknown_plugin"
    assert unknown_plugin.value.status_code == 404

    with pytest.raises(ChannelRemoteError) as unknown_method:
        await client.rpc("voice", "missing")
    assert unknown_method.value.code == "unknown_method"
    assert unknown_method.value.status_code == 404


@pytest.mark.asyncio
async def test_channel_rejects_replayed_nonce():
    app = _build_app()
    body = json.dumps(
        {"plugin": "voice", "method": "add", "params": {"a": 1, "b": 2}},
        separators=(",", ":"),
    ).encode("utf-8")
    headers = signed_headers(
        SECRET,
        "studio-test",
        "POST",
        RPC_PATH,
        body,
        timestamp=int(time.time()),
        nonce="replay-me",
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://voice") as client:
        first = await client.post(RPC_PATH, content=body, headers=headers)
        second = await client.post(RPC_PATH, content=body, headers=headers)
    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "replayed_request"


@pytest.mark.asyncio
async def test_channel_rejects_stale_timestamp():
    app = _build_app()
    body = json.dumps(
        {"plugin": "voice", "method": "add", "params": {"a": 1, "b": 2}},
        separators=(",", ":"),
    ).encode("utf-8")
    headers = signed_headers(
        SECRET,
        "studio-test",
        "POST",
        RPC_PATH,
        body,
        timestamp=int(time.time()) - 1000,
        nonce="stale-nonce",
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://voice"
    ) as client:
        response = await client.post(RPC_PATH, content=body, headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"


@pytest.mark.asyncio
async def test_install_channel_keeps_standalone_mode_when_unconfigured(monkeypatch):
    monkeypatch.delenv("PCL_NODE_ID", raising=False)
    monkeypatch.delenv("PCL_CHANNEL_SECRET", raising=False)
    app = FastAPI()
    assert install_channel(app, "voice") is False
    assert INFO_PATH not in {getattr(route, "path", "") for route in app.routes}


@pytest.mark.asyncio
async def test_install_channel_exposes_default_ping(monkeypatch):
    monkeypatch.setenv("PCL_NODE_ID", "voice-test")
    monkeypatch.setenv("PCL_CHANNEL_SECRET", SECRET)
    app = FastAPI()
    assert install_channel(app, "voice") is True

    client = ChannelClient(
        CALLER,
        {"voice": "http://voice"},
        transport=httpx.ASGITransport(app=app),
    )
    assert await client.rpc("voice", "ping") == {
        "pong": True,
        "plugin": "voice",
        "node_id": "voice-test",
    }
