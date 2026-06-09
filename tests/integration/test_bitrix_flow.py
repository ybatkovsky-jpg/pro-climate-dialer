"""
Integration tests for Bitrix24 integration.

Tests cover:
- Webhook handling
- Deal update flow
- Recording upload flow
"""

import pytest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from middleware.bitrix import BitrixClient, BitrixWebhookHandler
from middleware.models import BitrixToken, DealData


# ══════════════════════════════════════════════════════════════════════
#  Fixtures
# ══════════════════════════════════════════════════════════════════════

@pytest.fixture
def sample_token():
    return BitrixToken(
        access_token="test_access_token",
        refresh_token="test_refresh_token",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        client_id="test_client_id",
        client_secret="test_client_secret",
        portal="test.bitrix24.ru",
    )


@pytest.fixture
def mock_bitrix_client(sample_token):
    """BitrixClient with mocked HTTP client."""
    client = BitrixClient(
        portal="test.bitrix24.ru",
        client_id="test_client_id",
        client_secret="test_client_secret",
        tokens=sample_token,
    )
    # Mock the HTTP client
    client._http = AsyncMock()
    return client


@pytest.fixture
def webhook_handler():
    return BitrixWebhookHandler(client=None)


# ══════════════════════════════════════════════════════════════════════
#  Test: webhook handling
# ══════════════════════════════════════════════════════════════════════

class TestWebhookHandling:
    """Tests for Bitrix24 webhook event processing."""

    def test_install_handler_extracts_tokens(self, webhook_handler):
        request_data = {
            "auth": {
                "access_token": "new_access",
                "refresh_token": "new_refresh",
                "expires_in": 3600,
                "client_id": "app_id",
                "client_secret": "app_secret",
                "domain": "mycompany.bitrix24.ru",
            }
        }
        token = webhook_handler.handle_install(request_data)
        assert token.access_token == "new_access"
        assert token.refresh_token == "new_refresh"
        assert token.portal == "mycompany.bitrix24.ru"

    def test_install_handler_missing_token_raises(self, webhook_handler):
        request_data = {
            "auth": {
                "access_token": "",  # Missing
                "refresh_token": "new_refresh",
            }
        }
        with pytest.raises(ValueError, match="Missing"):
            webhook_handler.handle_install(request_data)

    @pytest.mark.asyncio
    async def test_handle_event_without_client(self, webhook_handler):
        """Events should be handled gracefully when no client is configured."""
        # Should not raise
        await webhook_handler.handle_event("ONCRMDEAL_UPDATE", {
            "FIELDS": {"ID": "123"}
        })

    @pytest.mark.asyncio
    async def test_handle_non_deal_event(self, mock_bitrix_client):
        handler = BitrixWebhookHandler(client=mock_bitrix_client)
        result = await mock_bitrix_client.handle_webhook({
            "event": "UNKNOWN_EVENT",
            "data": {},
        })
        assert result is None


# ══════════════════════════════════════════════════════════════════════
#  Test: deal update flow
# ══════════════════════════════════════════════════════════════════════

class TestDealUpdateFlow:
    """Tests for deal update operations via Bitrix24 API."""

    @pytest.mark.asyncio
    async def test_get_deal_parses_response(self, mock_bitrix_client):
        """Test that get_deal correctly parses the Bitrix24 API response."""
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {
            "result": {
                "ID": "42",
                "TITLE": "Кондиционер для офиса",
                "STAGE_ID": "NEW",
                "ASSIGNED_BY_ID": "1",
                "PHONE": [{"VALUE": "79001234567"}],
            }
        }
        mock_bitrix_client._http.get = AsyncMock(return_value=mock_response)

        deal = await mock_bitrix_client.get_deal("42")
        assert deal is not None
        assert deal.deal_id == "42"
        assert deal.title == "Кондиционер для офиса"
        assert deal.stage == "NEW"
        assert deal.contact_phone == "79001234567"

    @pytest.mark.asyncio
    async def test_parse_deal_with_contact_name(self, mock_bitrix_client):
        raw = {
            "ID": "55",
            "TITLE": "Test",
            "STAGE_ID": "WON",
            "CONTACT_NAME": "Иван Петров",
            "PHONE": [{"VALUE": "79123456789"}],
        }
        deal = BitrixClient._parse_deal(raw)
        assert deal.contact_name == "Иван Петров"
        assert deal.contact_phone == "79123456789"

    @pytest.mark.asyncio
    async def test_parse_deal_with_custom_fields(self, mock_bitrix_client):
        raw = {
            "ID": "66",
            "TITLE": "Test",
            "STAGE_ID": "NEW",
            "UF_CRM_CUSTOM_FIELD": "custom_value",
        }
        deal = BitrixClient._parse_deal(raw)
        assert "UF_CRM_CUSTOM_FIELD" in deal.custom_fields
        assert deal.custom_fields["UF_CRM_CUSTOM_FIELD"] == "custom_value"


# ══════════════════════════════════════════════════════════════════════
#  Test: recording upload flow
# ══════════════════════════════════════════════════════════════════════

class TestRecordingUpload:
    """Tests for call recording upload to Bitrix24."""

    @pytest.mark.asyncio
    async def test_upload_nonexistent_file_fails(self, mock_bitrix_client):
        result = await mock_bitrix_client.upload_recording(
            deal_id="42",
            file_path="/nonexistent/file.wav",
        )
        assert result is False

    @pytest.mark.asyncio
    async def test_upload_recording_with_file(self, mock_bitrix_client, tmp_path):
        """Test uploading a real file (mocking the HTTP calls)."""
        # Create a dummy WAV file
        wav_file = tmp_path / "recording.wav"
        wav_file.write_bytes(b"RIFF" + b"\x00" * 100)

        # Mock the internal API calls
        mock_bitrix_client._call_api = AsyncMock(side_effect=[
            {"ID": "1"},  # deal.get response
            [{"ID": "1", "NAME": "CRM"}],  # storage list
        ])

        # Mock the file upload POST
        mock_response = MagicMock()
        mock_response.raise_for_status = MagicMock()
        mock_response.json.return_value = {"result": {"ID": "file_1"}}
        mock_bitrix_client._http.post = AsyncMock(return_value=mock_response)

        result = await mock_bitrix_client.upload_recording(
            deal_id="42",
            file_path=str(wav_file),
        )
        assert result is True
