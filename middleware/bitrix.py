"""
Bitrix24 Integration — Local App (Server type).

Handles:
  - App installation flow (install URL)
  - Event handler (deal updates, task creation)
  - CRM operations (create/update deals, contacts)
  - File storage in Bitrix24 Disk (call recordings)

Configuration:
  - Server-type Local App (NOT "API only" checkbox, NOT BitrixMobile)
  - Permissions: CRM + Disk
  - Menu name: "AI Звонки"
  - Handler URL: https://62.113.41.135/b24/handler
  - Install URL: https://62.113.41.135/b24/install
"""

import asyncio
import logging
import json
import re
import os
import time
from dataclasses import dataclass
from typing import Optional

import aiohttp

from .auth import b24_token_manager, B24Tokens
from .database import deal_repo, call_repo
from .models import Deal, DealStatus, CallRecord

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
B24_HANDLER_PATH = "/b24/handler"
B24_INSTALL_PATH = "/b24/install"
B24_APP_NAME = "AI Звонки"


class Bitrix24Client:
    """
    Client for Bitrix24 REST API.

    Handles:
      - Install flow (receiving and storing OAuth tokens)
      - CRM deal operations
      - CRM contact operations
      - Event handling (onAppInstall, onCrmDealUpdate, etc.)
      - File upload to Disk
    """

    def __init__(self):
        self._session: Optional[aiohttp.ClientSession] = None

    async def _ensure_session(self):
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

    # ------------------------------------------------------------------
    # Install flow
    # ------------------------------------------------------------------
    def handle_install(self, params: dict) -> B24Tokens:
        """
        Handle the Bitrix24 app installation callback.

        Bitrix24 sends auth tokens when the app is first installed.
        We store these tokens for future API calls.
        """
        if not isinstance(params, dict) or not params.get("AUTH_ID") or not params.get("REFRESH_ID"):
            raise ValueError("Missing Bitrix24 access or refresh token")
        tokens = B24Tokens(
            access_token=params.get("AUTH_ID", ""),
            refresh_token=params.get("REFRESH_ID", ""),
            expires_at=time.time() + int(params.get("AUTH_EXPIRES", 3600)),
            member_id=params.get("member_id", ""),
            domain=params.get("DOMAIN", ""),
        )
        b24_token_manager.save_tokens(tokens)
        logger.info("B24 app installed on domain: %s", tokens.domain)
        return tokens

    # ------------------------------------------------------------------
    # REST API calls
    # ------------------------------------------------------------------
    async def _api_call(self, method: str, params: Optional[dict] = None) -> Optional[dict]:
        """Make a Bitrix24 REST API call."""
        tokens = b24_token_manager.load_tokens()
        if not tokens or not tokens.access_token:
            logger.error("No B24 access token available")
            return None

        # If token expired, try to refresh
        if tokens.is_expired:
            tokens = await b24_token_manager.refresh_tokens()
            if not tokens:
                return None

        await self._ensure_session()

        url = f"https://{tokens.domain}/rest/{method}"
        params = params or {}
        params["auth"] = tokens.access_token

        try:
            async with self._session.post(url, json=params) as resp:
                if resp.status == 200:
                    return await resp.json()
                else:
                    error = await resp.text()
                    logger.error("B24 API error (%s): %s", method, error[:200])
                    return None
        except Exception:
            logger.exception("B24 API call failed: %s", method)
            return None

    async def staging_call(self, expected_domain, method, params):
        """Strict path for explicit staging delivery; reuse existing OAuth storage.

        Never refresh or retry a mutation here. An expired token must be
        refreshed by the existing authorized application before delivery.
        """
        allowed = {"crm.deal.get", "crm.deal.contact.items.get", "crm.contact.get",
                   "crm.timeline.comment.add", "crm.timeline.comment.get"}
        if method not in allowed:
            raise ValueError("unsupported staging CRM method")
        if not isinstance(expected_domain, str) or not re.fullmatch(
                r"[a-z0-9][a-z0-9-]*\.bitrix24\.(?:ru|com|de|eu|kz|by)", expected_domain):
            raise ValueError("explicit Bitrix24 cloud portal required")
        tokens = b24_token_manager.load_tokens()
        if (not tokens or not tokens.access_token or tokens.is_expired
                or tokens.domain != expected_domain):
            raise RuntimeError("staging CRM authorization unavailable")
        timeout = aiohttp.ClientTimeout(total=5, connect=2)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as http:
            async with http.post(f"https://{expected_domain}/rest/{method}",
                                 json={**params, "auth": tokens.access_token},
                                 allow_redirects=False) as response:
                if response.status != 200 or response.content_type != "application/json":
                    raise RuntimeError("CRM response not confirmed")
                data = bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    data.extend(chunk)
                    if len(data) > 262144:
                        raise RuntimeError("CRM response too large")
                result = json.loads(data)
                if not isinstance(result, dict) or "error" in result or "result" not in result:
                    raise RuntimeError("CRM operation not confirmed")
                return result["result"]

    # ------------------------------------------------------------------
    # CRM Deal operations
    # ------------------------------------------------------------------
    async def get_deal(self, deal_id: str) -> Optional[dict]:
        """Get a CRM deal by ID."""
        result = await self._api_call("crm.deal.get", {"id": deal_id})
        return result.get("result") if result else None

    async def create_deal(self, title: str, phone: str,
                          contact_name: str = "",
                          source_id: Optional[str] = None) -> Optional[str]:
        """Create a new CRM deal. Returns deal ID on success."""
        fields = {
            "TITLE": title,
            "PHONE": [{"VALUE": phone, "VALUE_TYPE": "MOBILE"}],
            "CATEGORY_ID": 0,  # Default pipeline
            "STAGE_ID": "NEW",
        }
        if contact_name:
            fields["CONTACT_NAME"] = contact_name
        if source_id:
            fields["SOURCE_ID"] = source_id

        result = await self._api_call("crm.deal.add", {"fields": fields})
        if result and result.get("result"):
            deal_id = str(result["result"])
            logger.info("Created B24 deal: %s for %s", deal_id, phone)
            return deal_id
        return None

    async def update_deal(self, deal_id: str, fields: dict) -> bool:
        """Update a CRM deal."""
        result = await self._api_call("crm.deal.update", {
            "id": deal_id,
            "fields": fields,
        })
        return result and result.get("result", False)

    async def update_deal_stage(self, deal_id: str, stage_id: str) -> bool:
        """Update the stage of a CRM deal."""
        return await self.update_deal(deal_id, {"STAGE_ID": stage_id})

    async def add_deal_comment(self, deal_id: str, comment: str) -> bool:
        """Add a comment to a CRM deal's timeline."""
        result = await self._api_call("crm.timeline.comment.add", {
            "fields": {
                "ENTITY_ID": deal_id,
                "ENTITY_TYPE": "deal",
                "COMMENT": comment,
            },
        })
        return result and result.get("result", False)

    # ------------------------------------------------------------------
    # CRM Contact operations
    # ------------------------------------------------------------------
    async def get_contact_by_phone(self, phone: str) -> Optional[dict]:
        """Find a contact by phone number."""
        result = await self._api_call("crm.contact.list", {
            "filter": {"PHONE": phone},
            "select": ["ID", "NAME", "LAST_NAME", "PHONE"],
        })
        if result and result.get("result"):
            contacts = result["result"]
            return contacts[0] if contacts else None
        return None

    async def create_contact(self, name: str, phone: str) -> Optional[str]:
        """Create a new CRM contact. Returns contact ID."""
        parts = name.split(" ", 1)
        first_name = parts[0]
        last_name = parts[1] if len(parts) > 1 else ""

        fields = {
            "NAME": first_name,
            "LAST_NAME": last_name,
            "PHONE": [{"VALUE": phone, "VALUE_TYPE": "MOBILE"}],
        }
        result = await self._api_call("crm.contact.add", {"fields": fields})
        if result and result.get("result"):
            return str(result["result"])
        return None

    # ------------------------------------------------------------------
    # Event handling
    # ------------------------------------------------------------------
    async def handle_event(self, event: str, data: dict):
        """
        Handle an incoming event from Bitrix24.

        Events:
          - onAppInstall: App was installed
          - onCrmDealUpdate: Deal was updated
          - onCrmDealDelete: Deal was deleted
        """
        logger.info("B24 event: %s", event)

        if event == "onAppInstall":
            auth = data.get("auth", {})
            self.handle_install(auth)

        elif event == "onCrmDealUpdate":
            deal_data = data.get("data", {})
            deal_id = deal_data.get("FIELDS", {}).get("ID", "")
            if deal_id:
                await self._sync_deal_from_b24(deal_id)

        elif event == "onCrmDealDelete":
            deal_data = data.get("data", {})
            deal_id = deal_data.get("FIELDS", {}).get("ID", "")
            logger.info("Deal %s deleted in B24", deal_id)

    async def _sync_deal_from_b24(self, b24_deal_id: str):
        """Sync a deal from Bitrix24 to our local database."""
        b24_deal = await self.get_deal(b24_deal_id)
        if not b24_deal:
            return

        # Check if we already have this deal locally
        local_deal = deal_repo.get_by_bitrix_id(b24_deal_id)

        title = b24_deal.get("TITLE", "")
        stage = b24_deal.get("STAGE_ID", "NEW")
        phones = b24_deal.get("PHONE", [])
        phone = phones[0].get("VALUE", "") if phones else ""

        if local_deal:
            # Update existing deal
            local_deal.status = self._b24_stage_to_status(stage)
            deal_repo.update(local_deal)
        else:
            # Create new local deal
            deal = Deal(
                bitrix_deal_id=b24_deal_id,
                contact_name=title,
                phone=phone,
                source="bitrix",
                status=self._b24_stage_to_status(stage),
            )
            deal_repo.create(deal)
            logger.info("Synced new deal from B24: %s", b24_deal_id)

    @staticmethod
    def _b24_stage_to_status(stage: str) -> str:
        """Map Bitrix24 deal stage to our DealStatus."""
        stage_map = {
            "NEW": DealStatus.NEW.value,
            "PREPARATION": DealStatus.IN_PROGRESS.value,
            "PREPAYMENT_INVOICE": DealStatus.IN_PROGRESS.value,
            "EXECUTING": DealStatus.IN_PROGRESS.value,
            "WON": DealStatus.CLOSED_WON.value,
            "LOSE": DealStatus.CLOSED_LOST.value,
            "APOLOGY": DealStatus.CLOSED_LOST.value,
        }
        return stage_map.get(stage, DealStatus.NEW.value)

    # ------------------------------------------------------------------
    # Call result sync
    # ------------------------------------------------------------------
    async def sync_call_result(self, call_metrics) -> bool:
        """
        Sync call results back to Bitrix24.

        Adds a timeline comment and updates the deal stage when appropriate.
        Recording delivery to Bitrix24 Disk is NOT IMPLEMENTED and is not
        connected to this production result path.
        """
        if not call_metrics.deal_id:
            return False

        # Find the B24 deal
        local_deal = deal_repo.get_by_id(call_metrics.deal_id)
        if not local_deal or not local_deal.bitrix_deal_id:
            return False

        b24_deal_id = local_deal.bitrix_deal_id

        # Technical failures must not advance or close the sales pipeline.
        technical_failure = (getattr(getattr(call_metrics, "state", None), "value", None) == "failed"
                             or call_metrics.outcome in ("technical_failure", "error"))
        ttfa = "н/д" if call_metrics.ttfa_ms is None else f"{call_metrics.ttfa_ms:.0f}ms"
        heading = "AI Звонок: технический сбой" if technical_failure else "AI Звонок завершён"
        # Build comment
        comment = (
            f"{heading}\n"
            f"Телефон: {call_metrics.phone}\n"
            f"Сценарий: {call_metrics.scenario}\n"
            f"Длительность: {call_metrics.duration_s:.0f} сек\n"
            f"Ходов: {call_metrics.turns}\n"
            f"Результат: {call_metrics.outcome}\n"
            f"TTFA: {ttfa}\n"
            f"Push-попыток: {call_metrics.push_attempts}\n"
            f"Barge-in: {call_metrics.barge_ins}\n"
        )
        if call_metrics.hangup_cause:
            comment += f"Причина завершения: {call_metrics.hangup_cause}\n"

        if getattr(call_metrics, "recording_error", ""):
            comment += "Запись: технический сбой, аудиофайл не доставлен.\n"

        # Add timeline comment
        if not await self.add_deal_comment(b24_deal_id, comment):
            return False
        if technical_failure:
            return True

        # Update deal stage based on outcome
        stage_map = {
            "appointment": "PREPAYMENT_INVOICE",
            "callback": "NEW",
            "refusal": "LOSE",
            "transfer": "EXECUTING",
        }
        new_stage = stage_map.get(call_metrics.outcome)
        if new_stage and not await self.update_deal_stage(b24_deal_id, new_stage):
            return False

        logger.info("Synced call result to B24 deal %s: %s",
                     b24_deal_id, call_metrics.outcome)
        return True

    # ------------------------------------------------------------------
    # Disk operations (for call recordings)
    # ------------------------------------------------------------------
    async def upload_recording(self, deal_id: str, file_path: str,
                               file_name: Optional[str] = None) -> bool:
        """
        INCOMPLETE: legacy recording-reference helper, not a Disk upload.

        True only confirms the reference comment. No file is transferred,
        no file_id exists, and sync_call_result does not invoke this helper.
        """
        if not os.path.exists(file_path):
            logger.error("Recording file not found: %s", file_path)
            return False

        # For MVP, we add a comment with a link
        # Full Disk upload requires multi-step API:
        # 1. disk.storage.uploadfile
        # 2. Upload file to returned URL
        name = file_name or os.path.basename(file_path)
        comment = f"🎙 Запись звонка: {name} (файл не загружен в Bitrix24 Disk)"
        if not await self.add_deal_comment(deal_id, comment):
            return False
        logger.info("Recording reference added to B24 deal %s (Disk upload incomplete)", deal_id)
        return True


# Singleton
bitrix_client = Bitrix24Client()
