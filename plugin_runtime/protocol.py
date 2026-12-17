"""Protocol constants and configuration for the plugin control channel."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

PROTOCOL_VERSION = "1"
CHANNEL_PREFIX = "/plugin-channel/v1"
INFO_PATH = f"{CHANNEL_PREFIX}/info"
RPC_PATH = f"{CHANNEL_PREFIX}/rpc"

NODE_HEADER = "x-pcl-node"
TIMESTAMP_HEADER = "x-pcl-timestamp"
NONCE_HEADER = "x-pcl-nonce"
SIGNATURE_HEADER = "x-pcl-signature"

NODE_ENV = "PCL_NODE_ID"
SECRET_ENV = "PCL_CHANNEL_SECRET"
ALLOWED_NODES_ENV = "PCL_CHANNEL_ALLOWED_NODES"
PEERS_ENV = "PCL_PEERS"
MAX_SKEW_ENV = "PCL_CHANNEL_MAX_SKEW_SECONDS"
NONCE_TTL_ENV = "PCL_CHANNEL_NONCE_TTL_SECONDS"


class ChannelError(Exception):
    """An error that may be returned to the remote channel peer."""

    def __init__(self, code: str, message: str, status_code: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class ChannelRemoteError(RuntimeError):
    """A non-ok response received from a channel peer."""

    def __init__(self, code: str, message: str, status_code: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _positive_int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive")
    return value


def parse_peers_env(raw: str | None = None) -> dict[str, str]:
    """Parse ``PCL_PEERS`` as a JSON object of plugin name -> base URL."""
    value = os.getenv(PEERS_ENV, "") if raw is None else raw
    if not value.strip():
        return {}
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{PEERS_ENV} must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{PEERS_ENV} must be a JSON object")
    peers: dict[str, str] = {}
    for name, url in parsed.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{PEERS_ENV} contains an empty peer name")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            raise ValueError(f"{PEERS_ENV}[{name!r}] must be an http(s) URL")
        peers[name] = url.rstrip("/")
    return peers


@dataclass(frozen=True)
class ChannelConfig:
    """Configuration for one side of the channel.

    ``plugin`` is the local plugin name served by this node. The shared secret
    authenticates requests; encryption/confidentiality is supplied by the
    deployment transport (SSH tunnel, WireGuard, or TLS reverse proxy).
    """

    node_id: str
    secret: str = field(repr=False)
    plugin: str
    allowed_nodes: frozenset[str] = field(default_factory=frozenset)
    max_skew_seconds: int = 300
    nonce_ttl_seconds: int = 600

    def __post_init__(self) -> None:
        if not self.node_id or not self.node_id.strip():
            raise ValueError("channel node_id must not be empty")
        if not self.plugin or not self.plugin.strip():
            raise ValueError("channel plugin name must not be empty")
        if len(self.secret) < 16:
            raise ValueError("channel secret must be at least 16 characters")
        if self.max_skew_seconds <= 0 or self.nonce_ttl_seconds <= 0:
            raise ValueError("channel timing limits must be positive")

    @classmethod
    def from_env(cls, plugin: str) -> "ChannelConfig | None":
        """Load the channel config.

        Returning ``None`` when neither credential variable is present keeps
        standalone and legacy entrypoints unchanged. A partially configured
        channel is an error and fails closed.
        """
        node_id = os.getenv(NODE_ENV, "").strip()
        secret = os.getenv(SECRET_ENV, "")
        if not node_id and not secret:
            return None
        if not node_id or not secret:
            raise ValueError(f"{NODE_ENV} and {SECRET_ENV} must be set together")
        allowed = frozenset(
            item.strip()
            for item in os.getenv(ALLOWED_NODES_ENV, "").split(",")
            if item.strip()
        )
        return cls(
            node_id=node_id,
            secret=secret,
            plugin=plugin,
            allowed_nodes=allowed,
            max_skew_seconds=_positive_int_env(MAX_SKEW_ENV, 300),
            nonce_ttl_seconds=_positive_int_env(NONCE_TTL_ENV, 600),
        )
