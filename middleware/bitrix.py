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
        from .api import B24InstallRequest
        from pydantic import ValidationError
        try:
            params = B24InstallRequest.model_validate(params).model_dump()
        except ValidationError:
            raise ValueError("Invalid installation parameters") from None
        tokens = B24Tokens(
            access_token=params.get("AUTH_ID", ""),
            refresh_token=params.get("REFRESH_ID", ""),
            expires_at=time.time() + int(params.get("AUTH_EXPIRES", 3600)),
            member_id=params.get("member_id", ""),
            domain=params.get("DOMAIN", ""),
        )
        b24_token_manager.save_tokens(tokens)
        logger.info("B24 app installed")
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

        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.bitrix24\.(?:ru|com|de|eu|kz|by)", tokens.domain):
            logger.error("Invalid Bitrix24 portal")
            return None
        url = f"https://{tokens.domain}/rest/{method}"
        params = params or {}
        params["auth"] = tokens.access_token

        try:
            async with self._session.post(url, json=params, allow_redirects=False) as resp:
                if resp.status == 200:
                    return await resp.json()
                else:
                    logger.error("B24 API error: HTTP %d", resp.status)
                    return None
        except Exception:
            logger.error("B24 API call failed")
            return None

    def outbox_portal(self):
        tokens = b24_token_manager.load_tokens()
        return tokens.domain if tokens else ""

    async def outbox_call(self, expected_domain, method, params):
        allowed = {"crm.deal.get","crm.deal.contact.items.get","crm.contact.get",
                   "crm.timeline.comment.add","crm.timeline.comment.get","crm.deal.update",
                   "disk.storage.uploadfile","disk.file.get"}
        if method not in allowed:
            raise ValueError("unsupported outbox method")
        if not isinstance(expected_domain,str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.bitrix24\.(?:ru|com|de|eu|kz|by)",expected_domain):
            raise ValueError("explicit CRM portal required")
        tokens=b24_token_manager.load_tokens()
        if not tokens or not tokens.access_token or tokens.is_expired or tokens.domain!=expected_domain:
            from core.provider_contract import ProviderFailure
            raise ProviderFailure("bitrix","authentication")
        await self._ensure_session()
        async with self._session.post(f"https://{expected_domain}/rest/{method}",
                json={**params,"auth":tokens.access_token},allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=5,connect=2)) as response:
            if response.status!=200:
                from core.provider_contract import http_failure
                raise http_failure("bitrix",response.status,"bitrix")
            data=await response.json()
            if not isinstance(data,dict) or "error" in data or "result" not in data:
                from core.provider_contract import ProviderFailure
                raise ProviderFailure("bitrix","invalid_response")
            return data["result"]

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
            logger.info("Created B24 deal")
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
        logger.info("B24 event received")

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
            logger.info("Deal deleted in B24")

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
            logger.info("Synced new deal from B24")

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
        """Compatibility path; never create a mutation outside the durable outbox."""
        from . import crm_outbox
        items = await crm_outbox.dispatch(self, call_metrics.call_id)
        return bool(items) and all(item["state"] == "confirmed" for item in items)

    # ------------------------------------------------------------------
    # Disk operations (for call recordings)
    # ------------------------------------------------------------------
    @staticmethod
    def validate_upload(portal,target):
        from urllib.parse import urlsplit
        if not isinstance(target,dict) or not isinstance(target.get("uploadUrl"),str) or not isinstance(target.get("field"),str):
            from core.provider_contract import ProviderFailure
            raise ProviderFailure("bitrix","invalid_response")
        url=target["uploadUrl"]
        field=target["field"]
        parts=urlsplit(url)
        if (parts.scheme!="https" or parts.hostname!=portal or parts.username or parts.password
                or parts.port not in (None,443) or parts.fragment
                or not re.fullmatch(r"[A-Za-z0-9_]{1,64}",field)):
            raise ValueError("unsafe upload target")
        return url,field

    async def recording_upload(self,portal,url,field,name,data):
        self.validate_upload(portal,{"uploadUrl":url,"field":field})
        await self._ensure_session()
        form=aiohttp.FormData()
        form.add_field(field,data,filename=name,content_type="audio/wav")
        async with self._session.post(url,data=form,allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=60,connect=5)) as response:
            if response.status!=200:
                from core.provider_contract import http_failure
                raise http_failure("bitrix",response.status,"bitrix")
            result=await response.json()
            if not isinstance(result,dict) or "error" in result or not isinstance(result.get("result"),dict):
                from core.provider_contract import ProviderFailure
                raise ProviderFailure("bitrix","invalid_response")
            return result["result"]

    async def recording_download(self,portal,url,size):
        from core.provider_contract import ProviderFailure
        self.validate_upload(portal,{"uploadUrl":url,"field":"file"})
        await self._ensure_session()
        async with self._session.get(url,allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=60,connect=5)) as response:
            if response.status!=200:
                from core.provider_contract import http_failure
                raise http_failure("bitrix",response.status,"bitrix")
            data=bytearray()
            async for chunk in response.content.iter_chunked(65536):
                data.extend(chunk)
                if len(data)>size:
                    raise ProviderFailure("bitrix","invalid_response",message="download size mismatch")
            if len(data)!=size:
                raise ProviderFailure("bitrix","invalid_response",message="download size mismatch")
            return bytes(data)

    async def upload_recording(self, deal_id, file_path, file_name=None):
        """Legacy path-only API disabled; use authenticated session delivery."""
        return False


bitrix_client = Bitrix24Client()
