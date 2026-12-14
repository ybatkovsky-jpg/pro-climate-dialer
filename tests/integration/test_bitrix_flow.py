"""Offline integration of the active Bitrix24 client and inbound webhook routes."""
import time
from unittest.mock import AsyncMock

import pytest

from middleware.models import Deal, DealStatus
from middleware.classifier import ClassificationResult, TextIntent, TextClassifier
from middleware.whatcrm import WhatCRMClient
import middleware.api as api


def assert_rest_call(transport, method, params):
    transport.session.post.assert_called_once_with(
        f"https://test.bitrix24.ru/rest/{method}",
        json={**params, "auth": "offline-access"},
    )


class TestWebhookHandling:
    def test_install_handler_extracts_tokens(self, crm_transport):
        before = time.time()
        token = crm_transport.client.handle_install({
            "AUTH_ID": "new_access", "REFRESH_ID": "new_refresh",
            "AUTH_EXPIRES": 3600, "DOMAIN": "mycompany.bitrix24.ru",
            "member_id": "member-1",
        })
        assert token.access_token == "new_access"
        assert token.refresh_token == "new_refresh"
        assert token.domain == "mycompany.bitrix24.ru"
        assert token.member_id == "member-1"
        assert before + 3600 <= token.expires_at <= time.time() + 3600
        assert crm_transport.store.load_tokens() == token
        crm_transport.session.post.assert_not_called()

    def test_install_handler_missing_token_raises(self, crm_transport):
        original = crm_transport.store.load_tokens()
        with pytest.raises(ValueError, match="Missing"):
            crm_transport.client.handle_install({
                "AUTH_ID": "", "REFRESH_ID": "new_refresh",
                "DOMAIN": "mycompany.bitrix24.ru",
            })
        assert crm_transport.store.load_tokens() == original
        crm_transport.session.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_handle_event_without_client(self, crm_transport, isolated_repos):
        # The old separate webhook-handler class is gone. An incomplete deal
        # event must be ignored before any external client or DB is touched.
        assert await crm_transport.client.handle_event(
            "onCrmDealUpdate", {"data": {"FIELDS": {}}}
        ) is None
        crm_transport.session.post.assert_not_called()
        assert isolated_repos.deals.get_by_status("new") == []

    @pytest.mark.asyncio
    async def test_handle_non_deal_event(self, crm_transport, api_client, monkeypatch):
        monkeypatch.setattr(api, "bitrix_client", crm_transport.client)
        assert await crm_transport.client.handle_event("UNKNOWN_EVENT", {}) is None
        response = await api_client.post("/b24/handler", json={
            "event": "UNKNOWN_EVENT", "data": {},
        })
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        crm_transport.session.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_whatcrm_webhook_persists_and_classifies(self, isolated_repos, api_client, monkeypatch):
        phone = "79001234567"
        deal_id = isolated_repos.deals.create(Deal(phone=phone))
        client = WhatCRMClient()
        send = AsyncMock(return_value="offline-message")
        monkeypatch.setattr(client, "send_message", send)
        monkeypatch.setattr(api, "whatcrm_client", client)
        message = "Сколько стоит кондиционер?"
        classified = TextClassifier().classify(message)
        assert isinstance(classified, ClassificationResult)
        assert classified.intent is TextIntent.PRICE_INQUIRY
        assert classified.confidence == 1.0
        response = await api_client.post("/webhook/whatcrm", json={
            "event": "message.received",
            "data": {"sender_phone": phone, "text": message,
                     "channel": "telegram", "message_id": "incoming-1"},
        })
        assert response.status_code == 200
        assert response.json() == {"status": "processed", "intent": "price", "requires_review": False}
        records = isolated_repos.messages.get_by_deal(deal_id)
        assert len(records) == 1
        assert (records[0].phone, records[0].text, records[0].channel, records[0].direction) == (
            phone, message, "telegram", "inbound"
        )
        send.assert_awaited_once()
        reply = send.await_args.args[0]
        assert reply.phone == phone and reply.channel == "telegram"
        assert reply.text == TextClassifier().get_auto_reply(TextIntent.PRICE_INQUIRY)
        assert isolated_repos.deals.get_by_id(deal_id).status == DealStatus.NEW.value

    @pytest.mark.asyncio
    async def test_whatcrm_callback_is_not_confirmed(self, isolated_repos, api_client, monkeypatch):
        phone = "79001234568"
        deal_id = isolated_repos.deals.create(Deal(phone=phone))
        client = WhatCRMClient()
        send = AsyncMock(return_value="offline-message")
        monkeypatch.setattr(client, "send_message", send)
        monkeypatch.setattr(api, "whatcrm_client", client)
        response = await api_client.post("/webhook/whatcrm", json={
            "event": "message.received", "data": {
                "sender_phone": phone, "text": "Перезвоните позже",
                "channel": "max", "message_id": "incoming-2",
            },
        })
        assert response.status_code == 200
        assert response.json() == {"status": "processed", "intent": "callback", "requires_review": True}
        deal = isolated_repos.deals.get_by_id(deal_id)
        assert deal.status == DealStatus.NEW.value
        assert deal.callback_at is None
        assert len(isolated_repos.messages.get_by_deal(deal_id)) == 1
        send.assert_not_awaited()
        ignored = await api_client.post("/webhook/whatcrm", json={"event": "message.delivered"})
        assert ignored.status_code == 200
        assert ignored.json() == {"status": "ignored"}
        assert len(isolated_repos.messages.get_by_deal(deal_id)) == 1


class TestDealUpdateFlow:
    @pytest.mark.asyncio
    async def test_get_deal_parses_response(self, crm_transport):
        raw = {"ID": "42", "TITLE": "Кондиционер для офиса", "STAGE_ID": "NEW",
               "ASSIGNED_BY_ID": "1", "PHONE": [{"VALUE": "79001234567"}]}
        crm_transport.response.json.return_value = {"result": raw}
        deal = await crm_transport.client.get_deal("42")
        assert deal == raw
        assert deal["ID"] == "42"
        assert deal["TITLE"] == "Кондиционер для офиса"
        assert deal["STAGE_ID"] == "NEW"
        assert deal["PHONE"][0]["VALUE"] == "79001234567"
        assert_rest_call(crm_transport, "crm.deal.get", {"id": "42"})

    @pytest.mark.asyncio
    async def test_parse_deal_with_contact_name(self, crm_transport):
        # get_deal now returns the raw CRM mapping, not a deleted DealData DTO.
        raw = {"ID": "55", "TITLE": "Test", "STAGE_ID": "WON",
               "CONTACT_NAME": "Иван Петров", "PHONE": [{"VALUE": "79123456789"}]}
        crm_transport.response.json.return_value = {"result": raw}
        deal = await crm_transport.client.get_deal("55")
        assert deal == raw
        assert deal["CONTACT_NAME"] == "Иван Петров"
        assert deal["PHONE"][0]["VALUE"] == "79123456789"
        assert_rest_call(crm_transport, "crm.deal.get", {"id": "55"})

    @pytest.mark.asyncio
    async def test_parse_deal_with_custom_fields(self, crm_transport):
        raw = {"ID": "66", "TITLE": "Test", "STAGE_ID": "NEW",
               "UF_CRM_CUSTOM_FIELD": "custom_value"}
        crm_transport.response.json.return_value = {"result": raw}
        deal = await crm_transport.client.get_deal("66")
        assert deal == raw
        assert "UF_CRM_CUSTOM_FIELD" in deal
        assert deal["UF_CRM_CUSTOM_FIELD"] == "custom_value"
        assert_rest_call(crm_transport, "crm.deal.get", {"id": "66"})

    @pytest.mark.asyncio
    async def test_deal_event_synchronizes_real_repository(self, crm_transport, isolated_repos, api_client, monkeypatch):
        monkeypatch.setattr(api, "bitrix_client", crm_transport.client)
        raw = {"ID": "77", "TITLE": "Тест", "STAGE_ID": "NEW",
               "PHONE": [{"VALUE": "79000000077"}]}
        crm_transport.response.json.return_value = {"result": raw}
        # Current handler expects the event data envelope within its data argument.
        payload = {"event": "onCrmDealUpdate", "data": {"data": {"FIELDS": {"ID": "77"}}}}
        response = await api_client.post("/b24/handler", json=payload)
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        deal = isolated_repos.deals.get_by_bitrix_id("77")
        assert deal is not None
        assert deal.phone == "79000000077"
        assert deal.source == "bitrix"
        assert deal.status == DealStatus.NEW.value
        raw["STAGE_ID"] = "WON"
        response = await api_client.post("/b24/handler", json=payload)
        assert response.status_code == 200
        updated = isolated_repos.deals.get_by_bitrix_id("77")
        assert updated.id == deal.id
        assert updated.status == DealStatus.CLOSED_WON.value
        assert crm_transport.session.post.call_count == 2


class TestRecordingUpload:
    @pytest.mark.asyncio
    async def test_upload_nonexistent_file_fails(self, crm_transport, tmp_path):
        assert await crm_transport.client.upload_recording(
            deal_id="42", file_path=str(tmp_path / "missing.wav")
        ) is False
        crm_transport.session.post.assert_not_called()

    @pytest.mark.asyncio
    async def test_upload_recording_with_file(self, crm_transport, tmp_path):
        """Legacy method only adds a reference comment, NOT a Disk upload."""
        wav = tmp_path / "recording.wav"
        wav.write_bytes(b"RIFF" + b"\x00" * 100)
        assert await crm_transport.client.upload_recording("42", str(wav)) is True
        assert_rest_call(crm_transport, "crm.timeline.comment.add", {"fields": {
            "ENTITY_ID": "42", "ENTITY_TYPE": "deal",
            "COMMENT": "🎙 Запись звонка: recording.wav (файл не загружен в Bitrix24 Disk)",
        }})
        assert "disk.storage.uploadfile" not in repr(crm_transport.session.post.call_args)

    @pytest.mark.asyncio
    async def test_recording_reference_failure_is_not_success(self, crm_transport, tmp_path):
        wav = tmp_path / "recording.wav"
        wav.write_bytes(b"RIFF" + b"\x00" * 100)
        crm_transport.response.json.return_value = {"result": False}
        assert await crm_transport.client.upload_recording("42", str(wav)) is False
        assert crm_transport.session.post.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["query", "event"])
async def test_invalid_install_returns_400_without_token_overwrite(
    route, crm_transport, api_client, monkeypatch, caplog
):
    monkeypatch.setattr(api, "bitrix_client", crm_transport.client)
    original = crm_transport.store.load_tokens()
    params = {"REFRESH_ID": "offline-new-refresh", "DOMAIN": "test.bitrix24.ru"}
    if route == "query":
        response = await api_client.get("/b24/install", params=params)
    else:
        response = await api_client.post("/b24/handler", json={
            "event": "onAppInstall", "data": {"auth": params},
        })
    assert response.status_code == 400
    assert response.json() == {"detail": "Invalid Bitrix24 installation parameters"}
    assert crm_transport.store.load_tokens() == original
    assert "Rejected invalid Bitrix24 installation" in caplog.text
    assert "offline-new-refresh" not in caplog.text
    crm_transport.session.post.assert_not_called()
