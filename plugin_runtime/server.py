"""Authenticated server-side channel router and local method registry."""
from __future__ import annotations

import inspect
import json
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse

from .protocol import (
    INFO_PATH,
    NODE_HEADER,
    NONCE_HEADER,
    PROTOCOL_VERSION,
    RPC_PATH,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    ChannelConfig,
    ChannelError,
)
from .signing import sign_request, signature_matches

logger = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any], "ChannelContext"], Any | Awaitable[Any]]


@dataclass(frozen=True)
class ChannelContext:
    caller_node: str
    plugin: str
    method: str
    request_id: str


class MethodRegistry:
    """Named handlers exposed by one local plugin over the channel."""

    _NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$")

    def __init__(self, plugin: str):
        if not plugin or not plugin.strip():
            raise ValueError("plugin name must not be empty")
        self.plugin = plugin
        self._handlers: dict[str, Handler] = {}

    def register(self, name: str, handler: Handler) -> None:
        if not self._NAME.fullmatch(name):
            raise ValueError(f"invalid channel method name: {name!r}")
        if not callable(handler):
            raise TypeError("channel handler must be callable")
        if name in self._handlers:
            raise ValueError(f"channel method already registered: {name}")
        self._handlers[name] = handler

    def get(self, name: str) -> Handler | None:
        return self._handlers.get(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._handlers))


class _ReplayCache:
    def __init__(self, ttl_seconds: int):
        self._ttl = ttl_seconds
        self._seen: dict[tuple[str, str], float] = {}
        self._lock = threading.Lock()

    def accept(self, node_id: str, nonce: str, now: float) -> bool:
        key = (node_id, nonce)
        with self._lock:
            expiry = self._seen.get(key)
            if expiry is not None and expiry > now:
                return False
            self._seen[key] = now + self._ttl
            if len(self._seen) > 2048:
                self._seen = {
                    existing: expires
                    for existing, expires in self._seen.items()
                    if expires > now
                }
            return True


def _error(
    code: str,
    message: str,
    *,
    status_code: int,
    request_id: str | None = None,
) -> JSONResponse:
    content: dict[str, Any] = {"ok": False, "error": {"code": code, "message": message}}
    if request_id:
        content["request_id"] = request_id
    return JSONResponse(status_code=status_code, content=content)


def create_channel_router(
    config: ChannelConfig,
    registry: MethodRegistry,
    *,
    clock: Callable[[], float] = time.time,
) -> APIRouter:
    """Create the signed health/info and RPC routes for one plugin."""
    if config.plugin != registry.plugin:
        raise ValueError("channel config and method registry plugin mismatch")

    router = APIRouter()
    replay = _ReplayCache(config.nonce_ttl_seconds)

    def authenticate(request: Request, body: bytes) -> ChannelContext:
        node_id = request.headers.get(NODE_HEADER)
        timestamp = request.headers.get(TIMESTAMP_HEADER)
        nonce = request.headers.get(NONCE_HEADER)
        supplied = request.headers.get(SIGNATURE_HEADER)
        if not (node_id and timestamp and nonce and supplied):
            raise ChannelError("unauthenticated", "missing channel credentials", 401)
        if config.allowed_nodes and node_id not in config.allowed_nodes:
            raise ChannelError("forbidden", "channel peer is not allowed", 403)
        if not timestamp.isdigit():
            raise ChannelError("unauthenticated", "invalid channel timestamp", 401)
        now = clock()
        if abs(now - int(timestamp)) > config.max_skew_seconds:
            raise ChannelError("unauthenticated", "channel timestamp is outside the allowed window", 401)
        expected = sign_request(
            config.secret,
            request.method,
            request.url.path,
            node_id,
            timestamp,
            nonce,
            body,
        )
        if not signature_matches(expected, supplied):
            raise ChannelError("unauthenticated", "invalid channel signature", 401)
        if not replay.accept(node_id, nonce, now):
            raise ChannelError("replayed_request", "channel request was already seen", 409)
        return ChannelContext(
            caller_node=node_id,
            plugin=config.plugin,
            method="",
            request_id=str(uuid.uuid4()),
        )

    @router.get(INFO_PATH)
    async def channel_info(request: Request):
        try:
            authenticate(request, b"")
        except ChannelError as exc:
            return _error(exc.code, exc.message, status_code=exc.status_code)
        return JSONResponse(
            content={
                "ok": True,
                "result": {
                    "protocol": PROTOCOL_VERSION,
                    "node_id": config.node_id,
                    "plugin": config.plugin,
                    "methods": list(registry.names),
                },
            }
        )

    @router.post(RPC_PATH)
    async def channel_rpc(request: Request):
        body = await request.body()
        request_id: str | None = None
        try:
            context = authenticate(request, body)
            try:
                payload = json.loads(body or b"{}")
            except (UnicodeDecodeError, json.JSONDecodeError):
                raise ChannelError("invalid_request", "request body must be JSON", 400) from None
            if not isinstance(payload, dict):
                raise ChannelError("invalid_request", "request body must be an object", 400)
            target = payload.get("plugin")
            method = payload.get("method")
            params = payload.get("params", {})
            raw_request_id = payload.get("request_id")
            if not isinstance(target, str) or not target:
                raise ChannelError("invalid_request", "plugin is required", 400)
            if raw_request_id is not None:
                if not isinstance(raw_request_id, str) or not raw_request_id:
                    raise ChannelError("invalid_request", "request_id must be a non-empty string", 400)
                request_id = raw_request_id
            else:
                request_id = str(uuid.uuid4())
            if target != registry.plugin:
                raise ChannelError("unknown_plugin", "target plugin is not served here", 404)
            if not isinstance(method, str) or not method:
                raise ChannelError("invalid_request", "method is required", 400)
            if not isinstance(params, dict):
                raise ChannelError("invalid_request", "params must be an object", 400)
            handler = registry.get(method)
            if handler is None:
                raise ChannelError("unknown_method", "channel method is not registered", 404)
            context = ChannelContext(
                caller_node=context.caller_node,
                plugin=registry.plugin,
                method=method,
                request_id=request_id,
            )
            try:
                result = handler(params, context)
                if inspect.isawaitable(result):
                    result = await result
                json.dumps(result, allow_nan=False)
            except ChannelError:
                raise
            except (TypeError, ValueError):
                raise ChannelError("invalid_request", "handler returned non-JSON data", 400) from None
            return JSONResponse(
                content={"ok": True, "result": result, "request_id": request_id}
            )
        except ChannelError as exc:
            return _error(
                exc.code,
                exc.message,
                status_code=exc.status_code,
                request_id=request_id,
            )
        except PermissionError:
            return _error("forbidden", "channel method is not permitted", status_code=403,
                          request_id=request_id)
        except LookupError:
            return _error("not_found", "requested resource was not found", status_code=404,
                          request_id=request_id)
        except TimeoutError:
            return _error("timeout", "channel method timed out", status_code=504,
                          request_id=request_id)
        except Exception:
            logger.exception("Plugin channel handler failed")
            return _error("internal_error", "channel method failed", status_code=500,
                          request_id=request_id)

    return router


def install_channel(
    app: FastAPI,
    plugin: str,
    handlers: Mapping[str, Handler] | None = None,
    *,
    config: ChannelConfig | None = None,
) -> bool:
    """Install channel routes when channel credentials are configured.

    The default ``ping`` method is always available (unless a plugin supplies
    its own). No channel routes are added when neither credential variable is
    present, so existing standalone entrypoints keep their behavior.
    """
    if config is None:
        config = ChannelConfig.from_env(plugin)
        if config is None:
            return False
    if config.plugin != plugin:
        raise ValueError("channel config plugin does not match this plugin")
    registry = MethodRegistry(plugin)
    for name, handler in (handlers or {}).items():
        registry.register(name, handler)
    if registry.get("ping") is None:
        def ping(params: dict[str, Any], context: ChannelContext) -> dict[str, Any]:
            return {"pong": True, "plugin": context.plugin, "node_id": config.node_id}
        registry.register("ping", ping)
    app.include_router(create_channel_router(config, registry))
    return True
