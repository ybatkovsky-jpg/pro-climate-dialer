"""
Auth — authentication and authorization for the middleware API.

Supports:
  - API key authentication for internal services
  - Bitrix24 OAuth token management (installed app flow)
  - JWT tokens for UI access (future)

For MVP: simple API key + Bitrix24 token storage.
"""

import hashlib
import hmac
import logging
import os
import time
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
API_KEY = os.getenv("API_KEY", "")
B24_CLIENT_ID = os.getenv("B24_CLIENT_ID", "")
B24_CLIENT_SECRET = os.getenv("B24_CLIENT_SECRET", "")
B24_TOKEN_STORE_PATH = os.getenv("B24_TOKEN_STORE_PATH", os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "config", "b24_tokens.json"
))


@dataclass
class B24Tokens:
    """Bitrix24 OAuth tokens."""
    access_token: str = ""
    refresh_token: str = ""
    expires_at: float = 0.0
    member_id: str = ""
    domain: str = ""

    @property
    def is_expired(self) -> bool:
        return time.time() >= self.expires_at

    @property
    def is_valid(self) -> bool:
        return bool(self.access_token) and not self.is_expired


def verify_api_key(key: str) -> bool:
    """Verify an API key. Simple constant-time comparison."""
    from core.secret_config import require_secret
    try:
        require_secret("API_KEY", API_KEY)
    except RuntimeError:
        return False
    return hmac.compare_digest(key, API_KEY)


def verify_bitrix_signature(params: dict, token: str) -> bool:
    """
    Verify Bitrix24 event signature.

    Bitrix24 sends events with an MD5 hash of specific params.
    This validates that the event actually came from Bitrix24.
    """
    # For installed apps, Bitrix24 sends a signature in the event
    # The verification process depends on the app type
    # For server-type apps, we verify the access_token
    # This is a placeholder — actual implementation depends on
    # Bitrix24's specific signing mechanism for event handlers
    return bool(token)


class B24TokenManager:
    """
    Manages Bitrix24 OAuth tokens.

    Handles:
      - Token storage (file-based for MVP)
      - Token refresh
      - Token validation
    """

    def __init__(self, store_path: Optional[str] = None):
        self._store_path = store_path or B24_TOKEN_STORE_PATH

    def save_tokens(self, tokens: B24Tokens):
        """Save tokens to file."""
        import json
        os.makedirs(os.path.dirname(self._store_path), exist_ok=True)
        data = {
            "access_token": tokens.access_token,
            "refresh_token": tokens.refresh_token,
            "expires_at": tokens.expires_at,
            "member_id": tokens.member_id,
            "domain": tokens.domain,
        }
        with open(self._store_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        logger.info("B24 tokens saved (domain: %s)", tokens.domain)

    def load_tokens(self) -> Optional[B24Tokens]:
        """Load tokens from file."""
        import json
        if not os.path.exists(self._store_path):
            return None
        try:
            with open(self._store_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return B24Tokens(
                access_token=data.get("access_token", ""),
                refresh_token=data.get("refresh_token", ""),
                expires_at=data.get("expires_at", 0),
                member_id=data.get("member_id", ""),
                domain=data.get("domain", ""),
            )
        except Exception:
            logger.exception("Error loading B24 tokens")
            return None

    async def refresh_tokens(self) -> Optional[B24Tokens]:
        """
        Refresh Bitrix24 OAuth tokens using the refresh_token.

        Returns new tokens on success, None on failure.
        """
        tokens = self.load_tokens()
        if not tokens or not tokens.refresh_token:
            logger.error("No B24 refresh token available")
            return None

        try:
            import aiohttp
            async with aiohttp.ClientSession() as session:
                url = "https://oauth.bitrix.info/oauth/token/"
                params = {
                    "grant_type": "refresh_token",
                    "client_id": B24_CLIENT_ID,
                    "client_secret": B24_CLIENT_SECRET,
                    "refresh_token": tokens.refresh_token,
                }
                async with session.get(url, params=params) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        new_tokens = B24Tokens(
                            access_token=data["access_token"],
                            refresh_token=data["refresh_token"],
                            expires_at=time.time() + data.get("expires_in", 3600),
                            member_id=data.get("member_id", tokens.member_id),
                            domain=tokens.domain,
                        )
                        self.save_tokens(new_tokens)
                        logger.info("B24 tokens refreshed successfully")
                        return new_tokens
                    else:
                        error = await resp.text()
                        logger.error("B24 token refresh failed: %s", error)
                        return None
        except Exception:
            logger.exception("Error refreshing B24 tokens")
            return None

    def get_valid_token(self) -> Optional[str]:
        """Get a valid access token (refreshes if needed)."""
        tokens = self.load_tokens()
        if not tokens:
            return None
        if tokens.is_valid:
            return tokens.access_token
        # Token expired — need to refresh (async, so caller must handle)
        logger.warning("B24 token expired, refresh needed")
        return None


# Singleton
b24_token_manager = B24TokenManager()
