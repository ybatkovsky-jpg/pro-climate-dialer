"""C02 offline HTTP boundary, durable recording state and byte integrity."""
import hashlib
import os
import wave
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from core.provider_contract import ProviderFailure

from middleware import crm_recording as rec
from middleware.models import Deal, CallRecord, init_db
from middleware.database import get_connection


@pytest.fixture
def recording(isolated_repos,tmp_path,monkeypatch):
    from core import esl_client
    from core.recording_validation import wav_duration
    uid=str(uuid4())
    directory=tmp_path/"private"
    directory.mkdir(mode=0o700)
    path=directory/(uid+".wav")
    with wave.open(str(path),"wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x01\x00"*800)
    if os.name=="posix":
        path.chmod(0o600)
    else:
        # Windows offline fixture only: live POSIX ACL guard is unchanged.
        monkeypatch.setattr(rec,"validate_private_recording",wav_duration)
    monkeypatch.setattr(esl_client,"RECORD_DIR",str(directory))
    deal=isolated_repos.deals.create(Deal(phone="79001234567",bitrix_deal_id="42"))
    record=CallRecord(call_id=uid,phone="79001234567",deal_id=deal,status="completed",
                      outcome="appointment_requested_unconfirmed",recording_path=str(path))
    isolated_repos.calls.create(record,once=True,crm_binding=("42","test.bitrix24.ru"))
    return uid,path


def mock_http(transport,recording,*,before=200,after=200,attach_timeout=False):
    uid,path=recording
    raw=path.read_bytes()
    writes=[]
    saved={}
    upload="https://test.bitrix24.ru/rest/upload?token=offline"
    download="https://test.bitrix24.ru/disk/downloadFile/71/"
    def ctx(result,status=200,timeout=False):
        c=MagicMock()
        r=MagicMock(status=status)
        r.json=AsyncMock(side_effect=TimeoutError("lost reply")) if timeout else AsyncMock(return_value={"result":result})
        c.__aenter__.return_value=r
        return c
    def post(url,**kwargs):
        assert kwargs["allow_redirects"] is False
        if url==upload:
            form=kwargs["data"]
            fields=form._fields
            assert len(fields)==1 and fields[0][0]["name"]=="file"
            assert fields[0][0]["filename"]==uid+".wav"
            assert fields[0][2]==raw
            assert rec.get(uid)["status"]=="sending"
            writes.append("bytes")
            saved["file"]={"ID":"71","NAME":uid+".wav","SIZE":str(len(raw)),
                "STORAGE_ID":"5","DELETED_TYPE":"0","DOWNLOAD_URL":download}
            return ctx({"ID":"71"},200 if after==0 else after,timeout=after==0)
        method=url.rsplit("/",1)[-1]
        data=kwargs["json"]
        if method=="crm.deal.get":
            return ctx({"ID":"42","PHONE":[{"VALUE":"79001234567"}]})
        if method=="disk.storage.uploadfile":
            assert data["id"]=="5" and data["generateUniqueName"] is False
            assert data["data"]["NAME"]==uid+".wav"
            return ctx({"uploadUrl":upload,"field":"file"},before)
        if method=="disk.file.get":
            return ctx(saved["file"])
        if method=="crm.timeline.comment.add":
            writes.append("link")
            assert rec.get(uid)["status"]=="sending"
            fields=data["fields"]
            assert fields["ENTITY_ID"]=="42"
            assert str(path) not in fields["COMMENT"]
            assert download in fields["COMMENT"]
            saved["comment"]={"ID":"91",**fields}
            return ctx(91,timeout=attach_timeout)
        if method=="crm.timeline.comment.get":
            return ctx(saved["comment"])
        raise AssertionError(method)
    def get(url,**kwargs):
        assert url==download and kwargs["allow_redirects"] is False
        c=ctx(None)
        async def chunks(_):
            yield raw
        c.__aenter__.return_value.content.iter_chunked=chunks
        return c
    transport.session.post.side_effect=post
    transport.session.get.side_effect=get
    return writes,saved


@pytest.mark.asyncio
async def test_success_confirmed_noop(recording,crm_transport):
    uid,path=recording
    writes,_=mock_http(crm_transport,recording)
    row=await rec.dispatch(crm_transport.client,uid,"5")
    assert row["status"]=="confirmed" and row["file_id"]=="71" and row["comment_id"]=="91"
    assert row["size"]==path.stat().st_size
    assert row["sha256"]==hashlib.sha256(path.read_bytes()).hexdigest()
    assert writes==["bytes","link"]
    count=crm_transport.session.post.call_count
    assert await rec.dispatch(crm_transport.client,uid,"5")==row
    assert crm_transport.session.post.call_count==count


@pytest.mark.asyncio
@pytest.mark.parametrize("status,reason",[(401,"authentication"),(403,"authentication"),
    (429,"quota_exhausted"),(503,"provider_unavailable")])
async def test_prebyte_rejection_pending(recording,crm_transport,status,reason):
    uid,_=recording
    writes,_=mock_http(crm_transport,recording,before=status)
    row=await rec.dispatch(crm_transport.client,uid,"5")
    assert row["status"]=="pending" and row["reason"]==reason
    assert writes==[]
    writes,_=mock_http(crm_transport,recording)
    assert (await rec.dispatch(crm_transport.client,uid,"5"))["status"]=="confirmed"
    assert writes==["bytes","link"]


@pytest.mark.asyncio
async def test_timeout_after_bytes_read_only_reconcile(recording,crm_transport,isolated_repos):
    uid,_=recording
    writes,saved=mock_http(crm_transport,recording,after=0)
    row=await rec.dispatch(crm_transport.client,uid,"5")
    assert row["status"]=="unknown" and row["phase"]=="upload"
    assert writes==["bytes"]
    init_db(isolated_repos.path)
    rec.recover()
    await rec.dispatch(crm_transport.client,uid,"5")
    assert writes==["bytes"]
    saved["file"]["SIZE"]="1"
    with pytest.raises(ProviderFailure,match="remote file mismatch"):
        await rec.reconcile(crm_transport.client,uid,"71")
    saved["file"]["SIZE"]=str(row["size"])
    row=await rec.reconcile(crm_transport.client,uid,"71")
    assert row["phase"]=="attach" and row["status"]=="pending" and row["file_id"]=="71"
    assert writes==["bytes"]
    assert (await rec.dispatch(crm_transport.client,uid,"5"))["status"]=="confirmed"
    assert writes==["bytes","link"]


@pytest.mark.asyncio
async def test_attachment_timeout_no_duplicate(recording,crm_transport):
    uid,_=recording
    writes,_=mock_http(crm_transport,recording,attach_timeout=True)
    row=await rec.dispatch(crm_transport.client,uid,"5")
    assert row["status"]=="unknown" and row["phase"]=="attach"
    await rec.dispatch(crm_transport.client,uid,"5")
    assert (await rec.reconcile(crm_transport.client,uid,"91"))["status"]=="confirmed"
    assert writes==["bytes","link"]


def test_migration_and_interrupted_claim(recording,isolated_repos):
    uid,_=recording
    with get_connection() as db,db:
        db.execute("DROP TABLE crm_recordings")
    init_db(isolated_repos.path)
    init_db(isolated_repos.path)
    assert isolated_repos.calls.get_by_call_id(uid).recording_path
    assert rec.get(uid) is None
    rec.prepare(uid,"5")
    assert rec.change(uid,"upload","pending","sending")
    rec.recover()
    assert rec.get(uid)["status"]=="unknown"
    assert rec.prepare(uid,"5")["status"]=="unknown"


@pytest.mark.asyncio
async def test_changed_bytes_and_unsafe_target(recording,crm_transport):
    uid,path=recording
    rec.prepare(uid,"5")
    with path.open("ab") as f:
        f.write(b"x")
    writes,_=mock_http(crm_transport,recording)
    assert (await rec.dispatch(crm_transport.client,uid,"5"))["status"]=="pending"
    assert not writes
    with pytest.raises(ValueError):
        crm_transport.client.validate_upload("test.bitrix24.ru",{"uploadUrl":"https://evil.example/upload","field":"file"})


@pytest.mark.parametrize("old_status",["sending","unknown"])
def test_phase_transition_uses_old_phase_in_where(recording,old_status):
    uid,_=recording
    rec.prepare(uid,"5")
    assert rec.change(uid,"upload","pending",old_status)
    assert rec.change(uid,"upload",old_status,"pending",phase="attach",file_id="71")
    assert rec.get(uid)["phase"]=="attach"
    assert rec.get(uid)["file_id"]=="71"
    assert not rec.change(uid,"upload","pending","sending")


@pytest.mark.asyncio
@pytest.mark.parametrize("error",[TypeError,NameError,AttributeError])
@pytest.mark.parametrize("stage",["preflight","after_claim"])
async def test_programming_errors_propagate_without_retry(recording,crm_transport,monkeypatch,error,stage):
    uid,_=recording
    writes,_=mock_http(crm_transport,recording)
    if stage=="preflight":
        monkeypatch.setattr(crm_transport.client,"validate_upload",MagicMock(side_effect=error("defect")))
    else:
        original=crm_transport.client.recording_upload
        async def broken(*args):
            await original(*args)
            raise error("defect")
        monkeypatch.setattr(crm_transport.client,"recording_upload",broken)
    with pytest.raises(error,match="defect"):
        await rec.dispatch(crm_transport.client,uid,"5")
    assert rec.get(uid)["status"]==("pending" if stage=="preflight" else "sending")
    assert writes==([] if stage=="preflight" else ["bytes"])
    if stage=="after_claim":
        await rec.dispatch(crm_transport.client,uid,"5")
        rec.recover()
        assert rec.get(uid)["status"]=="unknown"
        await rec.dispatch(crm_transport.client,uid,"5")
        assert writes==["bytes"]
