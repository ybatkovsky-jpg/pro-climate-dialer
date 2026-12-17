"""Request signing for the plugin control channel."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Mapping

from .protocol import (
    NODE_HEADER,
    NONCE_HEADER,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
)


def body_sha256(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def canonical_request(
    method: str,
    path: str,
    node_id: str,
    timestamp: str | int,
    nonce: str,
    body: bytes,
) -> str:
    """Build the exact string covered by the HMAC signature."""
    return "\n".join((
        method.upper(),
        path,
        node_id,
        str(timestamp),
        nonce,
        body_sha256(body),
    ))


def sign_request(
    secret: str,
    method: str,
    path: str,
    node_id: str,
    timestamp: str | int,
    nonce: str,
    body: bytes,
) -> str:
    message = canonical_request(method, path, node_id, timestamp, nonce, body)
    return hmac.new(
        secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256
    ).hexdigest()


def signed_headers(
    secret: str,
    node_id: str,
    method: str,
    path: str,
    body: bytes,
    *,
    timestamp: str | int | None = None,
    nonce: str | None = None,
) -> dict[str, str]:
    """Return the four authentication headers for one request."""
    stamp = str(int(time.time()) if timestamp is None else timestamp)
    request_nonce = nonce or secrets.token_urlsafe(24)
    signature = sign_request(
        secret, method, path, node_id, stamp, request_nonce, body
    )
    return {
        NODE_HEADER: node_id,
        TIMESTAMP_HEADER: stamp,
        NONCE_HEADER: request_nonce,
        SIGNATURE_HEADER: signature,
    }


def signature_matches(expected: str, supplied: str) -> bool:
    return hmac.compare_digest(expected, supplied)
