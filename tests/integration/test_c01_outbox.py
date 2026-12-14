"""C01: actual SQLite transactions, actual Bitrix client, mocked HTTP boundary."""
import asyncio
import json
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from middleware import crm_outbox as outbox
from middleware.database import get_connection
from middleware.models import CallRecord, Deal, init_db


def create(repos, *, outcome="refusal", uid=None):
    phone="79001234567"
    deal_id=repos.deals.create(Deal(phone=phone,bitrix_deal_id="42"))
    record=CallRecord(call_id=uid or str(uuid4()),phone=phone,deal_id=deal_id,
                      status="completed",outcome=outcome)
    assert repos.calls.create(record,once=True,crm_binding=("42","test.bitrix24.ru"))
    return record


def install_http(transport,record, *, read_failure=False, after_write_timeout=False, stage_timeout=False):
    writes=[]
    remote={}
    stage="NEW"
    def post(url, **kwargs):
        nonlocal stage
        method=url.rsplit("/",1)[-1]
        data=kwargs["json"]
        ctx=MagicMock()
        response=MagicMock(status=200)
        ctx.__aenter__.return_value=response
        if method=="crm.deal.get":
            result={"ID":"42","PHONE":[{"VALUE":record.phone}],"STAGE_ID":stage}
            if read_failure:
                response.status=503
        elif method=="crm.timeline.comment.add":
            # Observe the committed local call and claimed outbox from a separate connection.
            with get_connection() as db:
                assert db.execute("SELECT COUNT(*) FROM calls WHERE call_id=?",(record.call_id,)).fetchone()[0]==1
                assert db.execute("SELECT state FROM crm_outbox WHERE session_uuid=? AND operation='comment'",
                                  (record.call_id,)).fetchone()[0]=="sending"
            writes.append(method)
            remote.update(ID="71",**data["fields"])
            result=71
            if after_write_timeout:
                response.json=AsyncMock(side_effect=TimeoutError("lost reply"))
                return ctx
        elif method=="crm.deal.update":
            writes.append(method)
            stage=data["fields"]["STAGE_ID"]
            result=True
            if stage_timeout:
                response.json=AsyncMock(side_effect=TimeoutError("lost stage reply"))
                return ctx
        elif method=="crm.timeline.comment.get":
            result=dict(remote)
        else:
            raise AssertionError(method)
        response.json=AsyncMock(return_value={"result":result})
        return ctx
    transport.session.post.side_effect=post
    return writes,remote


@pytest.mark.asyncio
async def test_success_and_duplicate_delivery(isolated_repos,crm_transport):
    r=create(isolated_repos)
    writes,_=install_http(crm_transport,r)
    result=await outbox.dispatch(crm_transport.client,r.call_id)
    assert [(x["operation"],x["state"],x["remote_id"]) for x in result]==[
        ("comment","confirmed","71"),("stage","confirmed","42")]
    assert not isolated_repos.calls.create(r,once=True,crm_binding=("42","test.bitrix24.ru"))
    await outbox.dispatch(crm_transport.client,r.call_id)
    assert writes==["crm.timeline.comment.add","crm.deal.update"]


@pytest.mark.asyncio
async def test_before_mutation_failure_pending_and_restart(isolated_repos,crm_transport):
    r=create(isolated_repos)
    writes,_=install_http(crm_transport,r,read_failure=True)
    assert all(x["state"]=="pending" for x in await outbox.dispatch(crm_transport.client,r.call_id))
    assert writes==[]
    init_db(isolated_repos.path)
    outbox.recover_interrupted()
    writes,_=install_http(crm_transport,r)
    assert all(x["state"]=="confirmed" for x in await outbox.dispatch(crm_transport.client,r.call_id))
    assert len(writes)==2


@pytest.mark.asyncio
async def test_timeout_after_write_unknown_reconcile_only_read(isolated_repos,crm_transport):
    r=create(isolated_repos)
    writes,remote=install_http(crm_transport,r,after_write_timeout=True)
    result=await outbox.dispatch(crm_transport.client,r.call_id)
    assert [x["state"] for x in result]==["unknown","pending"]
    await outbox.dispatch(crm_transport.client,r.call_id)
    assert writes==["crm.timeline.comment.add"]
    remote["ENTITY_ID"]="999"
    with pytest.raises(outbox.BindingError):
        await outbox.reconcile(crm_transport.client,r.call_id,"comment","71")
    remote["ENTITY_ID"]="42"
    result=await outbox.reconcile(crm_transport.client,r.call_id,"comment","71")
    assert result[0]["state"]=="confirmed" and result[0]["remote_id"]=="71"
    assert writes==["crm.timeline.comment.add"]
    await outbox.dispatch(crm_transport.client,r.call_id)
    assert writes==["crm.timeline.comment.add","crm.deal.update"]


@pytest.mark.asyncio
async def test_restart_sending_never_resends(isolated_repos,crm_transport):
    r=create(isolated_repos)
    with get_connection() as db,db:
        db.execute("UPDATE crm_outbox SET state='sending' WHERE operation='comment'")
    outbox.recover_interrupted()
    assert outbox.rows(r.call_id)[0]["state"]=="unknown"
    writes,_=install_http(crm_transport,r)
    await outbox.dispatch(crm_transport.client,r.call_id)
    assert writes==[]


@pytest.mark.asyncio
async def test_changed_local_binding_and_foreign_remote(isolated_repos,crm_transport):
    r=create(isolated_repos)
    writes,_=install_http(crm_transport,r)
    deal=isolated_repos.deals.get_by_id(r.deal_id)
    deal.bitrix_deal_id="99"
    isolated_repos.deals.update(deal)
    await outbox.dispatch(crm_transport.client,r.call_id)
    crm_transport.session.post.assert_not_called()
    deal.bitrix_deal_id="42"
    isolated_repos.deals.update(deal)
    crm_transport.session.post.side_effect=None
    crm_transport.response.json.return_value={"result":{"ID":"99","PHONE":[{"VALUE":r.phone}]}}
    await outbox.dispatch(crm_transport.client,r.call_id)
    assert all(x["state"]=="pending" for x in outbox.rows(r.call_id))
    assert writes==[]
    assert all(c.args[0].endswith("crm.deal.get") for c in crm_transport.session.post.call_args_list)


def test_atomic_rollback_and_old_database_migration(isolated_repos):
    r=create(isolated_repos)
    with get_connection() as db,db:
        db.execute("DROP TABLE crm_outbox")
    init_db(isolated_repos.path)
    init_db(isolated_repos.path)
    assert isolated_repos.calls.get_by_call_id(r.call_id)==r or isolated_repos.calls.get_by_call_id(r.call_id).outcome==r.outcome
    # Historical rows are not enqueued: their old remote delivery is unknown.
    assert outbox.rows()==[]
    with get_connection() as db,db:
        db.execute("CREATE TRIGGER reject_outbox BEFORE INSERT ON crm_outbox BEGIN SELECT RAISE(ABORT,'disk error'); END")
    import sqlite3
    r.call_id=str(uuid4())
    with pytest.raises(sqlite3.IntegrityError):
        isolated_repos.calls.create(r,once=True,crm_binding=("42","test.bitrix24.ru"))
    assert isolated_repos.calls.get_by_call_id(r.call_id) is None
    assert outbox.rows()==[]


@pytest.mark.asyncio
async def test_stage_timeout_matching_readback_is_not_confirmation(isolated_repos,crm_transport):
    r=create(isolated_repos)
    writes,_=install_http(crm_transport,r,stage_timeout=True)
    result=await outbox.dispatch(crm_transport.client,r.call_id)
    assert [x["state"] for x in result]==["confirmed","unknown"]
    with pytest.raises(RuntimeError,match="attribution unavailable"):
        await outbox.reconcile(crm_transport.client,r.call_id,"stage")
    await outbox.dispatch(crm_transport.client,r.call_id)
    assert writes==["crm.timeline.comment.add","crm.deal.update"]
    assert outbox.rows(r.call_id)[1]["remote_id"] is None


@pytest.mark.asyncio
async def test_concurrent_dispatch_claims_only_once(isolated_repos,crm_transport):
    r=create(isolated_repos)
    writes,_=install_http(crm_transport,r)
    original=crm_transport.client.outbox_call
    entered=asyncio.Event()
    release=asyncio.Event()
    async def transport(domain,method,params):
        if method=="crm.timeline.comment.add":
            entered.set()
            await release.wait()
        return await original(domain,method,params)
    crm_transport.client.outbox_call=transport
    first=asyncio.create_task(outbox.dispatch(crm_transport.client,r.call_id))
    try:
        await asyncio.wait_for(entered.wait(),2)
        second=await outbox.dispatch(crm_transport.client,r.call_id)
        assert [x["state"] for x in second]==["sending","pending"]
    finally:
        release.set()
        await first
    assert writes==["crm.timeline.comment.add","crm.deal.update"]


@pytest.fixture
def isolated_call_admission(isolated_repos, monkeypatch):
    from middleware import api
    from middleware.queue import CallQueue
    from middleware.circuit_store import CircuitStore
    from core import call_handler
    # Use the real persisted circuit, not the uninitialized singleton.
    queue = CallQueue(CircuitStore(isolated_repos.path))
    queue.restore_circuit()
    assert not queue.paused, queue.stats
    monkeypatch.setattr(api, "call_queue", queue)
    monkeypatch.setattr(call_handler, "_active_handler", None)
    return queue


@pytest.mark.asyncio
async def test_api_foreign_local_deal_rejected_before_originate(isolated_repos,api_client,monkeypatch,isolated_call_admission):
    from middleware import api,auth
    from core.esl_client import esl_client
    deal=isolated_repos.deals.create(Deal(phone="79001234567",bitrix_deal_id="42"))
    monkeypatch.setattr(auth,"API_KEY","offline-test-key")
    monkeypatch.setattr(api,"require_verified_media_route",lambda:None)
    originate=AsyncMock()
    monkeypatch.setattr(esl_client,"originate",originate)
    from unittest.mock import patch
    from middleware import outbound_session
    assert not isolated_call_admission.paused
    assert outbound_session.current() is None
    with patch.object(outbox, "binding", wraps=outbox.binding) as binding:
        response=await api_client.post("/api/call/start",headers={"X-API-Key":"offline-test-key"},
            json={"phone":"79001234568","deal_id":deal})
        assert response.status_code==409, response.text
        assert response.json()=={"detail":"deal binding mismatch"}
        binding.assert_called_once()
        assert binding.call_args.args[1:]==(deal,"79001234568","42")
    originate.assert_not_awaited()
    assert outbound_session.current() is None
    assert outbox.rows()==[]
    assert isolated_repos.calls.get_by_phone("79001234568")==[]


@pytest.mark.asyncio
async def test_api_paused_circuit_still_blocks_before_binding(isolated_repos,api_client,monkeypatch,isolated_call_admission):
    from middleware import api, auth, outbound_session
    from core.esl_client import esl_client
    from unittest.mock import patch
    deal=isolated_repos.deals.create(Deal(phone="79001234567",bitrix_deal_id="42"))
    monkeypatch.setattr(auth,"API_KEY","offline-test-key")
    monkeypatch.setattr(api,"require_verified_media_route",lambda:None)
    originate=AsyncMock()
    monkeypatch.setattr(esl_client,"originate",originate)
    for _ in range(3):
        isolated_call_admission.record_technical_failure()
    assert isolated_call_admission.paused
    with patch.object(outbox,"binding",wraps=outbox.binding) as binding:
        response=await api_client.post("/api/call/start",headers={"X-API-Key":"offline-test-key"},
            json={"phone":"79001234568","deal_id":deal})
        assert response.status_code==503
        assert response.json()=={"detail":"Outbound calls paused: operator check required"}
        binding.assert_not_called()
    originate.assert_not_awaited()
    assert outbound_session.current() is None
    assert outbox.rows()==[]
