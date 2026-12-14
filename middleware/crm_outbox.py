"""Durable middleware CRM delivery. No blind resend of a mutation."""
import asyncio
import json
import time
from uuid import UUID
from core.crm_delivery import positive_id, crm_phone
from .database import get_connection


class BindingError(RuntimeError):
    pass


def binding(db, local_id, phone, remote_id):
    row = db.execute("SELECT phone,bitrix_deal_id FROM deals WHERE id=?", (local_id,)).fetchone()
    if row is None or crm_phone(row["phone"]) is None or crm_phone(row["phone"]) != crm_phone(phone):
        raise BindingError("local deal phone mismatch")
    if crm_phone(phone) is None or row["bitrix_deal_id"] != remote_id:
        raise BindingError("local deal CRM mapping changed")
    if remote_id:
        positive_id(remote_id)
        if db.execute("SELECT COUNT(*) FROM deals WHERE bitrix_deal_id=?", (remote_id,)).fetchone()[0] != 1:
            raise BindingError("ambiguous CRM mapping")


def enqueue(db, record, remote_id, portal):
    """Called inside the same transaction as the first call INSERT."""
    # A changed binding must not destroy the local call history. Persist a
    # blocked outbox for operator review; dispatch always rechecks identity.
    try:
        binding(db, record.deal_id, record.phone, remote_id)
        valid = True
    except (BindingError, ValueError):
        valid = False
    if valid:
        db.execute("UPDATE deals SET last_call_id=?,last_call_outcome=?,updated_at=? WHERE id=?",
               (record.call_id, record.outcome, time.time(), record.deal_id))
    if not remote_id:
        return
    uid = str(UUID(record.call_id))
    technical = record.status == "failed" or record.outcome in ("technical_failure", "error")
    heading = "AI Звонок: технический сбой" if technical else "AI Звонок завершён"
    ttfa = "н/д" if record.ttfa_ms is None else f"{record.ttfa_ms:.0f}ms"
    comment = (f"{heading}\nUUID звонка: {uid}\nТелефон: {record.phone}\n"
               f"Сценарий: {record.scenario}\nДлительность: {record.duration_s:.0f} сек\n"
               f"Ходов: {record.turns}\nРезультат: {record.outcome}\nTTFA: {ttfa}\n"
               f"Push-попыток: {record.push_attempts}\nBarge-in: {record.barge_ins}\n")
    if record.hangup_cause:
        comment += f"Причина завершения: {record.hangup_cause}\n"
    if record.recording_error:
        comment += "Запись: технический сбой, аудиофайл не доставлен.\n"
    jobs = [("comment", {"fields": {"ENTITY_ID": remote_id, "ENTITY_TYPE": "deal", "COMMENT": comment}})]
    stage = None if technical else {"appointment":"PREPAYMENT_INVOICE","callback":"NEW",
                                    "refusal":"LOSE","transfer":"EXECUTING"}.get(record.outcome)
    if stage:
        jobs.append(("stage", {"id": remote_id, "fields": {"STAGE_ID": stage}}))
    for op, payload in jobs:
        db.execute("""INSERT INTO crm_outbox(session_uuid,operation,local_deal_id,bitrix_deal_id,
                      portal,phone,payload,state,updated_at) VALUES(?,?,?,?,?,?,?,'pending',?)""",
                   (uid, op, record.deal_id, remote_id, portal, record.phone,
                    json.dumps(payload, ensure_ascii=False), time.time()))
        if not valid:
            db.execute("UPDATE crm_outbox SET reason='binding_mismatch' WHERE session_uuid=? AND operation=?",(uid,op))


def rows(uid=None):
    with get_connection() as db:
        return [dict(r) for r in db.execute(
            "SELECT * FROM crm_outbox WHERE (? IS NULL OR session_uuid=?) ORDER BY id", (uid, uid))]


def recover_interrupted():
    """Only on exclusive application startup, never while a worker is live."""
    with get_connection() as db, db:
        db.execute("UPDATE crm_outbox SET state='unknown',reason='restart_during_send',updated_at=? WHERE state='sending'",
                   (time.time(),))


def transition(row, before, after, reason="", remote_id=None):
    with get_connection() as db, db:
        changed = db.execute("""UPDATE crm_outbox SET state=?,reason=?,remote_id=?,updated_at=?
                    WHERE id=? AND state=?""", (after, reason, remote_id, time.time(), row["id"], before))
        return changed.rowcount == 1


async def verify_remote(client, row):
    remote = await client.outbox_call(row["portal"], "crm.deal.get", {"id":row["bitrix_deal_id"]})
    if not isinstance(remote, dict) or positive_id(remote.get("ID")) != row["bitrix_deal_id"]:
        raise BindingError("remote deal mismatch")
    phones = remote.get("PHONE", [])
    if phones and (not isinstance(phones,list) or not any(isinstance(p,dict) and crm_phone(p.get("VALUE")) == crm_phone(row["phone"]) for p in phones)):
        raise BindingError("remote deal phone mismatch")
    if not phones:
        # Standard Bitrix deals often have no PHONE: verify exactly one linked contact.
        from core.crm_delivery import verify_deal
        async def read(domain, method, params):
            return await client.outbox_call(domain, method, params)
        from types import SimpleNamespace
        await verify_deal(SimpleNamespace(staging_call=read), row["portal"], row["bitrix_deal_id"], crm_phone(row["phone"]))


async def dispatch(client, uid=None):
    """Pending reads may be retried. Once claimed, never resend blindly."""
    for row in rows(uid):
        if row["state"] != "pending":
            continue
        if row["operation"] == "stage" and not any(
            x["operation"] == "comment" and x["state"] == "confirmed" for x in rows(row["session_uuid"])):
            continue
        try:
            with get_connection() as db:
                binding(db,row["local_deal_id"],row["phone"],row["bitrix_deal_id"])
            await verify_remote(client,row)
        except Exception:
            transition(row,"pending","pending","preflight_not_confirmed")
            continue
        # Revalidate mapping and claim in one SQLite transaction immediately before write.
        with get_connection() as db, db:
            db.execute("BEGIN IMMEDIATE")
            try:
                binding(db,row["local_deal_id"],row["phone"],row["bitrix_deal_id"])
            except (BindingError,ValueError):
                continue
            if row["operation"] == "stage":
                latest=db.execute("SELECT last_call_id FROM deals WHERE id=?",(row["local_deal_id"],)).fetchone()
                if latest[0]!=row["session_uuid"]:
                    db.execute("UPDATE crm_outbox SET reason='superseded_stage' WHERE id=? AND state='pending'",(row["id"],))
                    continue
            if db.execute("UPDATE crm_outbox SET state='sending',reason='',updated_at=? WHERE id=? AND state='pending'",
                          (time.time(),row["id"])).rowcount != 1:
                continue
        try:
            receipt = await client.outbox_call(row["portal"],
                {"comment":"crm.timeline.comment.add","stage":"crm.deal.update"}[row["operation"]],
                json.loads(row["payload"]))
            if row["operation"] == "comment":
                remote_id = positive_id(receipt)
            else:
                if receipt is not True:
                    raise RuntimeError("stage acknowledgement missing")
                # Bitrix update returns true, not a new object ID. Verify by read.
                deal = await client.outbox_call(row["portal"],"crm.deal.get",{"id":row["bitrix_deal_id"]})
                if positive_id(deal.get("ID")) != row["bitrix_deal_id"] or deal.get("STAGE_ID") != json.loads(row["payload"])["fields"]["STAGE_ID"]:
                    raise RuntimeError("stage readback mismatch")
                remote_id = row["bitrix_deal_id"]
            transition(row,"sending","confirmed","crm_acknowledged",remote_id)
        except asyncio.CancelledError:
            transition(row,"sending","unknown","cancelled_after_claim")
            raise
        except Exception:
            transition(row,"sending","unknown","mutation_unconfirmed")
    return rows(uid)


async def reconcile(client, uid, operation, remote_id=None):
    row = next((r for r in rows(uid) if r["operation"] == operation),None)
    if row is None or row["state"] != "unknown":
        raise RuntimeError("unknown delivery required")
    with get_connection() as db:
        binding(db,row["local_deal_id"],row["phone"],row["bitrix_deal_id"])
    await verify_remote(client,row)
    payload=json.loads(row["payload"])
    if operation == "comment":
        remote_id=positive_id(remote_id)
        item=await client.outbox_call(row["portal"],"crm.timeline.comment.get",{"id":remote_id})
        if (not isinstance(item,dict) or positive_id(item.get("ID"))!=remote_id
                or item.get("ENTITY_TYPE")!="deal" or positive_id(item.get("ENTITY_ID"))!=row["bitrix_deal_id"]
                or item.get("COMMENT")!=payload["fields"]["COMMENT"]):
            raise BindingError("comment does not match outbox")
    else:
        item=await client.outbox_call(row["portal"],"crm.deal.get",{"id":row["bitrix_deal_id"]})
        if positive_id(item.get("ID"))!=row["bitrix_deal_id"] or item.get("STAGE_ID")!=payload["fields"]["STAGE_ID"]:
            raise BindingError("stage not observed")
        # A matching stage alone cannot attribute a mutation to this session.
        # Keep unknown; only an acknowledged update plus readback confirms.
        raise RuntimeError("stage observed but mutation attribution unavailable")
    if not transition(row,"unknown","confirmed","readback_exact_comment",remote_id):
        raise RuntimeError("outbox changed during reconciliation")
    return rows(uid)
