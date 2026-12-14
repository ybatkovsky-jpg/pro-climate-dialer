"""C02: durable recording upload and verified deal timeline link."""
import asyncio
import aiohttp
import wave
from core.provider_contract import ProviderFailure
import hashlib
import time
from pathlib import Path
from uuid import UUID
from core.crm_delivery import positive_id
from core.recording_validation import validate_private_recording
from .database import get_connection
from .crm_outbox import binding, verify_remote, BindingError

# Expected operational failures only. Programming defects propagate; after
# a durable claim the sending state prevents another mutation until recovery.
DELIVERY_FAILURES = (ProviderFailure, aiohttp.ClientError, TimeoutError, BindingError)


def invalid_response(message):
    return ProviderFailure('bitrix', 'invalid_response', message=message)

MAX_BYTES=64*1024*1024


def snapshot(path,uid):
    from core.esl_client import RECORD_DIR
    expected=Path(RECORD_DIR)/(uid+".wav")
    if Path(path)!=expected:
        raise ValueError("recording path not owned by session")
    validate_private_recording(expected)
    with expected.open("rb") as source:
        data=source.read(MAX_BYTES+1)
    if not 0<len(data)<=MAX_BYTES:
        raise ValueError("recording size invalid")
    return data


def get(uid):
    with get_connection() as db:
        row=db.execute("SELECT * FROM crm_recordings WHERE session_uuid=?",(uid,)).fetchone()
        return dict(row) if row else None


def recover():
    with get_connection() as db,db:
        db.execute("UPDATE crm_recordings SET status='unknown',reason='restart_during_mutation' WHERE status='sending'")


def change(uid,expected_phase,before,after,reason="",**values):
    if not set(values)<={"file_id","comment_id","phase"}:
        raise ValueError("invalid state update")
    fields={"status":after,"reason":reason,"updated_at":time.time(),**values}
    with get_connection() as db,db:
        return db.execute("UPDATE crm_recordings SET "+",".join(k+"=?" for k in fields)
            +" WHERE session_uuid=? AND phase=? AND status=?",(*fields.values(),uid,expected_phase,before)).rowcount==1


def prepare(uid,storage):
    uid=str(UUID(uid))
    storage=positive_id(storage)
    previous=get(uid)
    if previous:
        if previous["storage_id"]!=storage:
            raise ValueError("storage changed")
        return previous
    with get_connection() as db:
        row=db.execute("""SELECT c.*,o.portal,o.bitrix_deal_id,o.local_deal_id
            FROM calls c JOIN crm_outbox o ON o.session_uuid=c.call_id AND o.operation='comment'
            WHERE c.call_id=?""",(uid,)).fetchone()
        if row is None or row["recording_error"] or not row["recording_path"]:
            raise ValueError("no finalized recording")
        binding(db,row["local_deal_id"],row["phone"],row["bitrix_deal_id"])
        data=snapshot(row["recording_path"],uid)
        with db:
            db.execute("""INSERT OR IGNORE INTO crm_recordings
                (session_uuid,storage_id,portal,local_deal_id,bitrix_deal_id,phone,name,size,sha256,phase,status,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,'upload','pending',?)""",
                (uid,storage,row["portal"],row["local_deal_id"],row["bitrix_deal_id"],row["phone"],
                 uid+".wav",len(data),hashlib.sha256(data).hexdigest(),time.time()))
    return get(uid)


def payload(row):
    with get_connection() as db:
        call=db.execute("SELECT recording_path FROM calls WHERE call_id=?",(row["session_uuid"],)).fetchone()
    try:
        data=snapshot(call[0],row['session_uuid'])
    except (ValueError, OSError, wave.Error, EOFError) as exc:
        raise ProviderFailure('local_recording','recording_unavailable') from exc
    if len(data)!=row["size"] or hashlib.sha256(data).hexdigest()!=row["sha256"]:
        raise ProviderFailure("local_recording","recording_changed")
    return data


async def identity(client,row):
    with get_connection() as db:
        binding(db,row["local_deal_id"],row["phone"],row["bitrix_deal_id"])
    try:
        await verify_remote(client,row)
    except ValueError as exc:
        raise invalid_response("invalid deal response") from exc


async def verify_file(client,row,file_id):
    info=await client.outbox_call(row["portal"],"disk.file.get",{"id":file_id})
    if not isinstance(info,dict):
        raise invalid_response("invalid file response")
    if (remote_id(info.get("ID"))!=file_id or info.get("NAME")!=row["name"]
        or str(info.get("SIZE"))!=str(row["size"]) or remote_id(info.get("STORAGE_ID"))!=row["storage_id"]
        or str(info.get("DELETED_TYPE"))!="0"):
        raise invalid_response("remote file mismatch")
    if not isinstance(info.get("DOWNLOAD_URL"),str):
        raise invalid_response("missing download URL")
    try:
        data=await client.recording_download(row["portal"],info["DOWNLOAD_URL"],row["size"])
    except ValueError as exc:
        raise invalid_response("unsafe download target") from exc
    if hashlib.sha256(data).hexdigest()!=row["sha256"]:
        raise invalid_response("remote hash mismatch")


def remote_id(value):
    try:
        return positive_id(value)
    except ValueError as exc:
        raise invalid_response("invalid remote ID") from exc


def comment(row):
    return ("Запись звонка "+row["session_uuid"]+"\n"
            +"https://"+row["portal"]+"/disk/downloadFile/"+row["file_id"]+"/")


def reason(exc):
    return getattr(exc,"reason",None) or ("provider_timeout" if isinstance(exc,TimeoutError) else "provider_transport_lost" if isinstance(exc,aiohttp.ClientError) else "binding_mismatch")


async def verify_comment(client,row,cid):
    item=await client.outbox_call(row["portal"],"crm.timeline.comment.get",{"id":cid})
    if not isinstance(item,dict) or not isinstance(item.get("ENTITY_TYPE"),str):
        raise invalid_response("invalid comment response")
    if (remote_id(item.get("ID"))!=cid or item["ENTITY_TYPE"].lower()!="deal"
        or remote_id(item.get("ENTITY_ID"))!=row["bitrix_deal_id"] or item.get("COMMENT")!=comment(row)):
        raise invalid_response("timeline binding mismatch")


async def dispatch(client,uid,storage):
    uid=str(UUID(uid))
    row=prepare(uid,storage)
    if row["status"]!="pending":
        return row
    try:
        await identity(client,row)
        if row["phase"]=="upload":
            data=payload(row)
            target=await client.outbox_call(row["portal"],"disk.storage.uploadfile",
                {"id":row["storage_id"],"data":{"NAME":row["name"]},"generateUniqueName":False})
            try:
                url,field=client.validate_upload(row["portal"],target)
            except ValueError as exc:
                raise invalid_response("unsafe upload target") from exc
        else:
            await verify_file(client,row,row["file_id"])
    except DELIVERY_FAILURES as exc:
        change(uid,row["phase"],"pending","pending",reason(exc))
        return get(uid)
    # No await between binding recheck and durable claim.
    with get_connection() as db,db:
        db.execute("BEGIN IMMEDIATE")
        binding(db,row["local_deal_id"],row["phone"],row["bitrix_deal_id"])
        if db.execute("""UPDATE crm_recordings SET status='sending',reason='',updated_at=?
                WHERE session_uuid=? AND phase=? AND status='pending'""",
                (time.time(),uid,row["phase"])).rowcount!=1:
            return get(uid)
    try:
        if row["phase"]=="upload":
            receipt=await client.recording_upload(row["portal"],url,field,row["name"],data)
            if not isinstance(receipt,dict):
                raise invalid_response("invalid upload receipt")
            file_id=remote_id(receipt.get("ID"))
            change(uid,"upload","sending","sending",file_id=file_id)
            await verify_file(client,row,file_id)
            change(uid,"upload","sending","pending",phase="attach",file_id=file_id)
        else:
            receipt=await client.outbox_call(row["portal"],"crm.timeline.comment.add",
                {"fields":{"ENTITY_ID":row["bitrix_deal_id"],"ENTITY_TYPE":"deal","COMMENT":comment(row)}})
            cid=remote_id(receipt)
            change(uid,"attach","sending","sending",comment_id=cid)
            await verify_comment(client,row,cid)
            change(uid,"attach","sending","confirmed",comment_id=cid)
    except asyncio.CancelledError:
        change(uid,row["phase"],"sending","unknown","cancelled")
        raise
    except DELIVERY_FAILURES as exc:
        change(uid,row["phase"],"sending","unknown",reason(exc))
        return get(uid)
    if row["phase"]=="upload":
        return await dispatch(client,uid,storage)
    return get(uid)


async def reconcile(client,uid,remote_id):
    uid=str(UUID(uid))
    row=get(uid)
    if not row or row["status"]!="unknown":
        raise ValueError("unknown delivery required")
    await identity(client,row)
    remote_id=positive_id(remote_id)
    if row["phase"]=="upload":
        if row["file_id"] and row["file_id"]!=remote_id:
            raise ValueError("file ID mismatch")
        await verify_file(client,row,remote_id)
        change(uid,"upload","unknown","pending",phase="attach",file_id=remote_id)
    else:
        if row["comment_id"] and row["comment_id"]!=remote_id:
            raise ValueError("comment ID mismatch")
        await verify_file(client,row,row["file_id"])
        await verify_comment(client,row,remote_id)
        change(uid,"attach","unknown","confirmed",comment_id=remote_id)
    return get(uid)
