"""
ЧтоCRM Integration — MAX + Telegram messaging via Telphin.

Status: MOCK for MVP. Real API integration when messenger is connected.

ЧтоCRM (Telphin) provides:
  - MAX messenger channel
  - Telegram channel
  - Unified API for sending/receiving messages

This module handles:
  - Sending messages via ЧтоCRM API
  - Receiving incoming messages (webhook)
  - Message delivery status tracking
"""

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from typing import Optional

import aiohttp

from .database import deal_repo, message_repo, def_code_repo
from .models import MessageRecord, MessageType

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
WHATCRM_API_URL = os.getenv("WHATCRM_API_URL", "https://api.whatcrms.io/v1")
WHATCRM_API_TOKEN = os.getenv("WHATCRM_API_TOKEN", "")  # Mock for now
WHATCRM_WEBHOOK_PATH = os.getenv("WHATCRM_WEBHOOK_PATH", "/webhook/whatcrm")

# Mock mode flag
MOCK_MODE = not bool(WHATCRM_API_TOKEN)


@dataclass
class WhatCRMMessage:
    """Message payload for ЧтоCRM API."""
    phone: str
    text: str
    channel: str  # "max" or "telegram"
    message_id: Optional[str] = None
    reply_to: Optional[str] = None


class WhatCRMClient:
    """
    Client for ЧтоCRM messaging API.

    MVP: Mock mode — messages are logged but not actually sent.
    Production: Full API integration with MAX + Telegram channels.
    """

    def __init__(self):
        self._session: Optional[aiohttp.ClientSession] = None
        self._mock_messages: list[dict] = []  # For testing/debugging

    async def _ensure_session(self):
        """Ensure aiohttp session exists."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={
                    "Authorization": f"Bearer {WHATCRM_API_TOKEN}",
                    "Content-Type": "application/json",
                }
            )

    async def send_message(self, msg: WhatCRMMessage) -> Optional[str]:
        """
        Send a message via ЧтоCRM.

        Returns the message ID on success, None on failure.
        """
        if MOCK_MODE:
            return await self._mock_send(msg)

        try:
            await self._ensure_session()

            payload = {
                "phone": msg.phone,
                "text": msg.text,
                "channel": msg.channel,
            }
            if msg.reply_to:
                payload["reply_to"] = msg.reply_to

            async with self._session.post(
                f"{WHATCRM_API_URL}/messages/send",
                json=payload,
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    msg_id = data.get("message_id", "")
                    logger.info("Message sent to %s via %s: %s",
                                msg.phone, msg.channel, msg_id)
                    return msg_id
                else:
                    error = await resp.text()
                    logger.error("ЧтоCRM send failed: %s", error)
                    return None

        except Exception:
            logger.exception("Error sending message via ЧтоCRM")
            return None

    async def _mock_send(self, msg: WhatCRMMessage) -> str:
        """Mock send — log the message instead of actually sending."""
        mock_id = f"mock_{int(time.time())}_{len(self._mock_messages)}"
        entry = {
            "id": mock_id,
            "phone": msg.phone,
            "text": msg.text,
            "channel": msg.channel,
            "sent_at": time.time(),
        }
        self._mock_messages.append(entry)
        logger.info("[MOCK] Message to %s via %s: %s",
                     msg.phone, msg.channel, msg.text[:50])
        return mock_id

    async def get_delivery_status(self, message_id: str) -> Optional[str]:
        """Check message delivery status."""
        if MOCK_MODE:
            return "delivered"  # Mock always delivered

        try:
            await self._ensure_session()
            async with self._session.get(
                f"{WHATCRM_API_URL}/messages/{message_id}/status",
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("status", "unknown")
                return None
        except Exception:
            logger.exception("Error checking delivery status")
            return None

    def handle_webhook(self, payload: dict) -> Optional[WhatCRMMessage]:
        """
        Parse an incoming webhook payload from ЧтоCRM.

        Returns a WhatCRMMessage for inbound messages, None otherwise.
        """
        try:
            event_type = payload.get("event", "")
            if event_type == "message.received":
                data = payload.get("data", {})
                return WhatCRMMessage(
                    phone=data.get("sender_phone", ""),
                    text=data.get("text", ""),
                    channel=data.get("channel", "max"),
                    message_id=data.get("message_id", ""),
                )
            return None
        except Exception:
            logger.exception("Error parsing ЧтоCRM webhook")
            return None

    @property
    def mock_messages(self) -> list[dict]:
        """Get all mock messages (for testing)."""
        return list(self._mock_messages)

    async def close(self):
        """Close the HTTP session."""
        if self._session and not self._session.closed:
            await self._session.close()


def determine_channel(phone: str) -> str:
    """
    Determine the message channel for a phone number.

    DEF-code routing:
      - МТС → MAX
      - Others → Telegram
    """
    return def_code_repo.get_route(phone)


# Singleton
whatcrm_client = WhatCRMClient()
