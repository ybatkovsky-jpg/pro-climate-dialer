"""Async client for the signed plugin control channel."""
from __future__ import annotations

import json
import uuid
from typing import Any, Mapping
from urllib.parse import urlsplit

import httpx

from .protocol import (
    INFO_PATH,
    RPC_PATH,
    ChannelConfig,
    ChannelRemoteError,
    parse_peers_env,
)
from .signing import signed_headers


class ChannelClient:
    """Call signed plugin-channel methods on another node."""

    def __init__(
        self,
        config: ChannelConfig,
        peers: Mapping[str, str] | None = None,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
    ):
        self.config = config
        self.peers = dict(peers) if peers is not None else parse_peers_env()
        self._transport = transport
        self._timeout = timeout

    @classmethod
    def from_env(cls, plugin: str) -> "ChannelClient":
        config = ChannelConfig.from_env(plugin)
        if config is None:
            raise RuntimeError(
                "PCL_NODE_ID and PCL_CHANNEL_SECRET are not configured"
            )
        return cls(config, parse_peers_env())

    def _url(self, path: str, *, plugin: str, peer: str | None = None) -> str:
        selector = peer or plugin
        if selector.startswith(("http://", "https://")):
            base = selector.rstrip("/")
        else:
            try:
                base = self.peers[selector].rstrip("/")
            except KeyError:
                raise KeyError(f"no channel peer configured for {selector!r}") from None
        return base + path

    async def _send(self, method: str, url: str, body: bytes) -> httpx.Response:
        path = urlsplit(url).path
        headers = signed_headers(
            self.config.secret,
            self.config.node_id,
            method,
            path,
            body,
        )
        if method == "POST":
            headers["Content-Type"] = "application/json"
        async with httpx.AsyncClient(
            transport=self._transport, timeout=self._timeout
        ) as client:
            return await client.request(method, url, content=body, headers=headers)

    @staticmethod
    def _decode(response: httpx.Response) -> Any:
        try:
            payload = response.json()
        except ValueError:
            raise ChannelRemoteError(
                "invalid_response",
                f"channel returned a non-JSON response (HTTP {response.status_code})",
                response.status_code,
            ) from None
        if not isinstance(payload, dict):
            raise ChannelRemoteError(
                "invalid_response", "channel returned a non-object response", response.status_code
            )
        if response.status_code != 200 or not payload.get("ok"):
            error = payload.get("error")
            if not isinstance(error, dict):
                error = {}
            raise ChannelRemoteError(
                str(error.get("code", "remote_error")),
                str(error.get("message", "channel call failed")),
                response.status_code,
            )
        return payload.get("result")

    async def info(self, plugin: str, *, peer: str | None = None) -> dict[str, Any]:
        response = await self._send("GET", self._url(INFO_PATH, plugin=plugin, peer=peer), b"")
        return self._decode(response)

    async def rpc(
        self,
        plugin: str,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        peer: str | None = None,
        request_id: str | None = None,
    ) -> Any:
        envelope = {
            "plugin": plugin,
            "method": method,
            "params": {} if params is None else params,
            "request_id": request_id or str(uuid.uuid4()),
        }
        body = json.dumps(
            envelope, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        response = await self._send(
            "POST", self._url(RPC_PATH, plugin=plugin, peer=peer), body
        )
        return self._decode(response)
