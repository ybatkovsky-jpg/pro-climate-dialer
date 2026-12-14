"""
API Routes — FastAPI router for the middleware API.

Endpoints:
  - POST /api/call/start — Start a call
  - POST /api/call/stop — Stop a call
  - GET  /api/call/status — Current call status
  - GET  /api/queue — Queue status
  - POST /api/queue/add — Add to queue
  - POST /api/queue/callback — Schedule callback
  - GET  /api/stats — Call statistics
  - GET  /api/deals — List deals
  - POST /api/message/send — Send a text message
  - B24 routes:
    - GET  /b24/install — Bitrix24 install handler
    - POST /b24/handler — Bitrix24 event handler
  - Webhook routes:
    - POST /webhook/whatcrm — ЧтоCRM incoming messages
"""

import asyncio
import sqlite3
import json
import logging
import time
from typing import Annotated, Literal, Optional
from uuid import UUID
import re

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, ConfigDict

from .auth import verify_api_key
from . import outbound_session, contact_consent
from .database import deal_repo, call_repo, message_repo, def_code_repo, get_connection
from .models import Deal, CallRecord, MessageRecord, DealStatus
from .queue import call_queue, QueueItem, QueueRejected
from .classifier import text_classifier
from .whatcrm import whatcrm_client, determine_channel, WhatCRMMessage
from .bitrix import bitrix_client
from . import crm_outbox

logger = logging.getLogger(__name__)

class PrivateRoute(APIRoute):
    """Authorize before body parsing and never echo Pydantic input or raw JSON."""
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def secured(request):
            if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
                check_api_key(request)
            try:
                return await handler(request)
            except RequestValidationError:
                raise HTTPException(status_code=422, detail="invalid request") from None
        return secured


router = APIRouter(route_class=PrivateRoute)


# ---------------------------------------------------------------------------
# Request / Response models
# ---------------------------------------------------------------------------
Phone = Annotated[str, Field(strict=True, pattern=r"^\+?[0-9]{10,15}$")]
Scenario = Annotated[str, Field(strict=True, pattern=r"^[A-Za-z0-9_-]{1,64}$")]
LocalID = Annotated[int, Field(strict=True, gt=0, le=2**63-1)]
RemoteID = Annotated[str, Field(strict=True, pattern=r"^[1-9][0-9]{0,15}$")]
ContactName = Annotated[str, Field(strict=True, max_length=200)]
Channel = Literal["max", "telegram"]
Token = Annotated[str, Field(strict=True, min_length=1, max_length=4096, pattern=r"^[!-~]+$")]
EventName = Annotated[str, Field(strict=True, pattern=r"^[A-Za-z0-9_.-]{1,64}$")]


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class StartCallRequest(StrictRequest):
    phone: Phone
    scenario: Scenario = "cold_call"
    deal_id: LocalID | None = None
    contact_name: ContactName | None = None
    confirm_retry: bool = Field(default=False, strict=True)


class AddToQueueRequest(StrictRequest):
    phones: Annotated[list[Phone], Field(min_length=1, max_length=100)]
    scenario: Scenario = "cold_call"
    priority: int = Field(default=0, strict=True, ge=0, le=100)
    contact_name: ContactName | None = None
    confirm_retry: bool = Field(default=False, strict=True)


class ScheduleCallbackRequest(StrictRequest):
    phone: Phone
    callback_at: float = Field(ge=0, le=4102444800, allow_inf_nan=False)
    deal_id: LocalID | None = None
    scenario: Scenario = "follow_up"


class SendMessageRequest(StrictRequest):
    phone: Phone
    text: str = Field(strict=True, min_length=1, max_length=4096)
    channel: Channel | None = None


class QueueCallbackRequest(StrictRequest):
    phone: Phone
    hours: float = Field(default=2.0, ge=0, le=8760, allow_inf_nan=False)
    scenario: Scenario = "follow_up"
    confirm_retry: bool = Field(default=False, strict=True)


class B24InstallRequest(StrictRequest):
    AUTH_ID: Token
    REFRESH_ID: Token
    AUTH_EXPIRES: int = Field(default=3600, ge=1, le=86400*30)
    DOMAIN: str = Field(strict=True, max_length=253, pattern=r"^[a-z0-9][a-z0-9-]*\.bitrix24\.(ru|com|de|eu|kz|by)$")
    member_id: str = Field(default="", strict=True, max_length=128, pattern=r"^[A-Za-z0-9_-]*$")


class B24Fields(StrictRequest):
    ID: RemoteID


class B24DealData(StrictRequest):
    FIELDS: B24Fields


class B24EventData(StrictRequest):
    auth: B24InstallRequest | None = None
    data: B24DealData | None = None


class B24EventRequest(StrictRequest):
    event: EventName
    data: B24EventData = Field(default_factory=B24EventData)


class WhatCRMData(StrictRequest):
    sender_phone: Phone
    text: str = Field(strict=True, min_length=1, max_length=4096)
    channel: Channel = "max"
    message_id: str = Field(default="", strict=True, max_length=128, pattern=r"^[A-Za-z0-9_.:-]*$")


class WhatCRMEvent(StrictRequest):
    event: EventName
    data: WhatCRMData | None = None


# ---------------------------------------------------------------------------
# API Key dependency
# ---------------------------------------------------------------------------
def check_api_key(request: Request) -> bool:
    """Header-only; URL credentials are never accepted."""
    key = request.headers.get("X-API-Key", "")
    if any(name.lower() == "api_key" for name in request.query_params):
        raise HTTPException(status_code=401, detail="API key must be supplied in header only")
    if not verify_api_key(key):
        raise HTTPException(status_code=401, detail="Invalid API key")
    return True


# ---------------------------------------------------------------------------
# Call endpoints
# ---------------------------------------------------------------------------

def check_contact_allowed(phone):
    try:
        contact_consent.assert_allowed(phone)
    except contact_consent.ContactSuppressed:
        raise HTTPException(status_code=409, detail="contact suppressed") from None
    except ValueError:
        raise HTTPException(status_code=422, detail="invalid phone") from None
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="contact permission unavailable") from None


def require_verified_media_route():
    """Release gate: this middleware has no verified end-to-end media adapter.

    Deliberately not an environment-variable override. Remove only when the
    concrete adapter, call correlation and teardown pass integration tests.
    Legacy agents are not controlled by this middleware gate.
    """
    raise HTTPException(status_code=503, detail="Outbound media route not verified")


@router.get("/api/health")
async def health_check():
    return {"status": "ok", "service": "pro-climate-dialer", "version": "8.0",
            "outbound_ready": False, "outbound_blocker": "media_route_not_verified"}


def _readiness_probe():
    """Lightweight readiness probe: state reachable and the ready schema present.

    The expensive PRAGMA integrity_check belongs to preflight/diagnostics, not
    to a health endpoint polled under load. The ready contract additionally
    requires runtime state created by the middleware startup (outbound circuit).
    """
    from core.deploy_checks import schema_problems
    with get_connection() as conn:
        conn.execute("SELECT 1").fetchone()
        problems = schema_problems(conn, ready=True)
    return problems


@router.get("/api/ready")
async def readiness_check():
    """D04 readiness: local state and schema usable; outbound stays gated."""
    checks = {"database": False, "schema": False}
    detail = {}
    try:
        # SQLite I/O runs in a worker thread; the event loop is never blocked.
        problems = await asyncio.to_thread(_readiness_probe)
        checks = {"database": True, "schema": not problems}
        detail["database"] = "ok"
        detail["schema"] = "ok" if not problems else "; ".join(problems[:8])
    except Exception as exc:
        detail["database"] = type(exc).__name__
    ready = all(checks.values())
    return JSONResponse(status_code=200 if ready else 503, content={
        "status": "ready" if ready else "not_ready",
        "service": "pro-climate-dialer", "version": "8.0.0",
        "checks": checks, "detail": detail,
        "outbound_ready": False, "outbound_blocker": "media_route_not_verified",
    })


@router.post("/api/call/start")
async def start_call(req: StartCallRequest, request: Request):
    """Start a call to the specified phone number."""
    check_api_key(request)
    check_contact_allowed(req.phone)
    require_verified_media_route()

    from core.esl_client import esl_client, CALLER_ID
    from core.telephony_contract import OriginateRejected, number
    from core.call_handler import CallHandler, CallConfig, set_active_handler, get_active_handler

    if call_queue.paused:
        raise HTTPException(status_code=503, detail="Outbound calls paused: operator check required")
    try:
        unresolved = outbound_session.current()
    except sqlite3.Error:
        raise HTTPException(status_code=503, detail="Outbound session storage unavailable") from None
    if unresolved is not None:
        raise HTTPException(status_code=409, detail="Unresolved outbound session; reconciliation required")
    # Reserve the slot even while originating (handler may still be IDLE).
    active = get_active_handler()
    if active is not None:
        raise HTTPException(status_code=409, detail="Call already in progress")

    try:
        number(req.phone, "destination")
        import re
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", req.scenario):
            raise ValueError("invalid scenario")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None

    # Create or find deal
    deal = None
    if req.deal_id:
        deal = deal_repo.get_by_id(req.deal_id)
    elif req.phone:
        deal = deal_repo.get_by_phone(req.phone)

    if req.deal_id and not deal:
        raise HTTPException(status_code=404, detail='local deal not found')
    if deal:
        try:
            with get_connection() as db:
                crm_outbox.binding(db, deal.id, req.phone, deal.bitrix_deal_id)
        except (crm_outbox.BindingError, ValueError):
            raise HTTPException(status_code=409, detail='deal binding mismatch') from None
    if not deal:
        deal = Deal(
            phone=req.phone,
            contact_name=req.contact_name or "",
            scenario=req.scenario,
            source="api",
        )
        deal.id = deal_repo.create(deal)

    crm_binding = (deal.bitrix_deal_id, bitrix_client.outbox_portal() if deal.bitrix_deal_id else '')
    # Create call handler
    config = CallConfig(
        phone=req.phone,
        scenario=req.scenario,
        deal_id=deal.id,
        contact_name=req.contact_name,
    )
    handler = CallHandler(config)
    admitted = None
    try:
        budget_hold = outbound_session.configured_budget()
        admitted = call_queue.admit_start(QueueItem(phone=req.phone,deal_id=deal.id,
            scenario=req.scenario,contact_name=req.contact_name),handler.call_id,
            confirm_retry=req.confirm_retry)
        outbound_session.claim(handler.call_id, phone=req.phone, scenario=req.scenario, budget_hold=budget_hold)
    except QueueRejected as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except contact_consent.ContactSuppressed:
        if admitted is not None:
            call_queue.mark_failed(admitted.phone,"contact_suppressed")
        raise HTTPException(status_code=409, detail='contact suppressed') from None
    except (sqlite3.Error, ValueError):
        if admitted is not None:
            call_queue.mark_failed(admitted.phone,"admission_failed")
        logger.exception("Outbound claim refused")
        raise HTTPException(status_code=503, detail="Outbound session storage or configuration unavailable") from None
    except RuntimeError:
        if admitted is not None:
            call_queue.mark_failed(admitted.phone,"admission_failed")
        raise HTTPException(status_code=409, detail="Unresolved outbound session; reconciliation required") from None
    handler._durable_session = True
    set_active_handler(handler)

    # Register completion callback
    async def on_complete(metrics):
        applied = False
        technical_failure = (metrics.state.value == "failed"
                             or metrics.outcome in ("technical_failure", "error"))
        outcome = "technical_failure" if technical_failure else metrics.outcome
        try:
            record = CallRecord(
                call_id=metrics.call_id,
                phone=metrics.phone,
                scenario=metrics.scenario,
                deal_id=deal.id,
                status="failed" if technical_failure else "completed",
                outcome=outcome,
                duration_s=metrics.duration_s,
                ttfa_ms=metrics.ttfa_ms,
                turns=metrics.turns,
                push_attempts=metrics.push_attempts,
                barge_ins=metrics.barge_ins,
                reprompts=metrics.reprompts,
                intents_json=json.dumps(metrics.intents, ensure_ascii=False),
                hangup_cause=metrics.hangup_cause,
                recording_path=metrics.recording_path,
                recording_error=metrics.recording_error,
                started_at=metrics.started_at,
                answered_at=metrics.answered_at,
                ended_at=metrics.ended_at,
            )
            applied = bool(call_repo.create(record, once=True, crm_binding=crm_binding))
            if not applied:
                return
            # The call insert and recording counters commit together in SQLite.
            if metrics.recording_error:
                call_queue.record_recording_failure(persisted=True)
            elif metrics.recording_path:
                call_queue.record_healthy_recording(persisted=True)
            from core.voice_accounting import observe
            with get_connection() as db, db:
                observe(db,metrics.call_id,None,None)
            outbound_session.release_completed(metrics.call_id)
            if crm_binding[0]:
                try:
                    await crm_outbox.dispatch(bitrix_client, metrics.call_id)
                except Exception:
                    logger.exception("CRM outbox dispatch failed for call %s", metrics.call_id)
        finally:
            try:
                if applied:
                    if technical_failure:
                        call_queue.record_technical_failure()
                        call_queue.mark_failed(metrics.phone, reason=metrics.hangup_cause, retry=False)
                    else:
                        if metrics.turns > 0:
                            call_queue.record_healthy_call()
                        call_queue.mark_completed(metrics.phone, outcome)
            finally:
                if get_active_handler() is handler:
                    set_active_handler(None)

    handler.on_complete(on_complete)

    # Originate call
    try:
        job_id = await esl_client.originate(
            destination=config.phone,
            caller_id=CALLER_ID,
            variables={"AI_Call": "1", "AI_Scenario": config.scenario},
            session_uuid=handler.call_id,
        )
    except OriginateRejected as exc:
        outbound_session.transition(handler.call_id, "terminal", exc.cause)
        handler.metrics.outcome = exc.outcome
        handler.metrics.hangup_cause = exc.cause
        await handler._cleanup()
        raise HTTPException(status_code=409, detail=exc.outcome) from None
    except asyncio.CancelledError:
        outbound_session.transition(handler.call_id, "unknown")
        handler.metrics.outcome = "technical_failure"
        handler.metrics.hangup_cause = "originate_cancelled"
        await handler._cleanup()
        raise
    except Exception:
        logger.exception("Originate failed")
        job_id = None

    if job_id != handler.call_id:
        outbound_session.transition(handler.call_id, "unknown")
        from core.call_handler import CallState
        handler.metrics.outcome = "technical_failure"
        handler.metrics.hangup_cause = "originate_failed"
        await handler._set_state(CallState.FAILED)
        await handler._cleanup()
        raise HTTPException(status_code=503, detail="Failed to originate call")

    outbound_session.transition(handler.call_id, "acknowledged")
    return {"status": "calling", "call_id": handler.call_id, "job_id": job_id}


@router.get("/api/crm/outbox")
async def crm_outbox_status(request: Request):
    check_api_key(request)
    return crm_outbox.rows()


@router.post("/api/crm/outbox/dispatch")
async def crm_outbox_dispatch(request: Request):
    check_api_key(request)
    return await crm_outbox.dispatch(bitrix_client)


class CRMReconcileRequest(StrictRequest):
    operation: Literal["comment", "stage"]
    remote_id: RemoteID | None = None


@router.post("/api/crm/outbox/{session_uuid}/reconcile")
async def crm_outbox_reconcile(session_uuid: str, req: CRMReconcileRequest, request: Request):
    check_api_key(request)
    try:
        session_uuid = str(UUID(session_uuid))
    except (ValueError, AttributeError):
        raise HTTPException(status_code=422, detail="invalid session UUID") from None
    try:
        return await crm_outbox.reconcile(bitrix_client, session_uuid, req.operation, req.remote_id)
    except (RuntimeError, ValueError):
        raise HTTPException(status_code=409, detail="CRM reconciliation not confirmed") from None


class RecordingDeliveryRequest(StrictRequest):
    storage_id: RemoteID


class RecordingReconcileRequest(StrictRequest):
    remote_id: RemoteID


@router.post("/api/crm/recordings/{session_uuid}/dispatch")
async def recording_dispatch(session_uuid: str, req: RecordingDeliveryRequest, request: Request):
    check_api_key(request)
    try:
        session_uuid = str(UUID(session_uuid))
    except (ValueError, AttributeError):
        raise HTTPException(status_code=422, detail="invalid session UUID") from None
    from . import crm_recording
    try:
        return await crm_recording.dispatch(bitrix_client, session_uuid, req.storage_id)
    except (ValueError, RuntimeError, OSError):
        raise HTTPException(status_code=409, detail="recording delivery unavailable") from None


@router.post("/api/crm/recordings/{session_uuid}/reconcile")
async def recording_reconcile(session_uuid: str, req: RecordingReconcileRequest, request: Request):
    check_api_key(request)
    try:
        session_uuid = str(UUID(session_uuid))
    except (ValueError, AttributeError):
        raise HTTPException(status_code=422, detail="invalid session UUID") from None
    from . import crm_recording
    try:
        return await crm_recording.reconcile(bitrix_client, session_uuid, req.remote_id)
    except (ValueError, RuntimeError, OSError):
        raise HTTPException(status_code=409, detail="recording reconciliation unconfirmed") from None


@router.post("/api/call/stop")
async def stop_call(request: Request):
    """Stop the current call."""
    check_api_key(request)
    from core.call_handler import get_active_handler

    handler = get_active_handler()
    if not handler or not handler.is_active:
        raise HTTPException(status_code=404, detail="No active call")

    await handler._initiate_hangup("api_stop")
    return {"status": "hanging_up"}


@router.get("/api/call/status")
async def call_status(request: Request):
    """Get current call status."""
    check_api_key(request)
    from core.call_handler import get_active_handler

    handler = get_active_handler()
    if not handler:
        return {"active": False}

    return {
        "active": handler.is_active,
        "call_id": handler.call_id,
        "state": handler.state.value,
        "metrics": {
            "phone": handler.metrics.phone,
            "turns": handler.metrics.turns,
            "duration_s": round(handler.metrics.duration_s, 1),
            "outcome": handler.metrics.outcome,
        },
    }


# ---------------------------------------------------------------------------
# Queue endpoints
# ---------------------------------------------------------------------------

@router.get("/api/calls/history")
async def calls_history(limit: int = Query(50, ge=1, le=500)):
    stats = call_repo.get_stats()
    return {"calls": [], "count": 0, "stats": stats}


@router.get("/api/queue")
async def queue_status(request: Request):
    """Get queue status."""
    check_api_key(request)
    return call_queue.stats


@router.get("/api/call/reconciliation")
async def reconciliation_status(request: Request):
    check_api_key(request)
    return {"session": outbound_session.current()}


@router.post("/api/call/reconcile/{session_uuid}")
async def reconcile_call(session_uuid: str, request: Request):
    """Explicit operator-only reconciliation, independent of the media gate."""
    check_api_key(request)
    from uuid import UUID
    from core.call_handler import get_active_handler
    try:
        session_uuid = str(UUID(session_uuid))
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid session UUID") from None
    if get_active_handler() is not None:
        raise HTTPException(status_code=409, detail="Local call handler still in progress")
    result = await outbound_session.reconcile(session_uuid)
    if result["decision"] == "released":
        return result
    raise HTTPException(status_code=503 if result["decision"] == "unavailable" else 409,
                        detail=result)


@router.post("/api/queue/resume")
async def resume_queue(request: Request):
    """Explicit operator acknowledgement after checking the services."""
    check_api_key(request)
    require_verified_media_route()
    from core.call_handler import get_active_handler
    from core.esl_client import esl_client
    if get_active_handler() is not None or call_queue.current_item is not None:
        raise HTTPException(status_code=409, detail="Call still in progress")
    if not esl_client.is_connected:
        raise HTTPException(status_code=503, detail="FreeSWITCH unavailable")
    try:
        call_queue.resume_after_operator_check()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail="Cannot safely resume outbound calls") from exc
    return call_queue.stats


@router.post("/api/queue/add")
async def add_to_queue(req: AddToQueueRequest, request: Request):
    """Add phone numbers to the call queue."""
    check_api_key(request)

    for phone in req.phones:
        check_contact_allowed(phone)
    added = 0
    for phone in req.phones:
        # Create or find deal
        deal = deal_repo.get_by_phone(phone)
        if not deal:
            deal = Deal(
                phone=phone,
                contact_name="",
                scenario=req.scenario,
                source="queue",
            )
            deal.id = deal_repo.create(deal)

        item = QueueItem(
            phone=phone,
            deal_id=deal.id,
            scenario=req.scenario,
            priority=req.priority,
            contact_name="",
        )
        try:
            call_queue.add(item,confirm_retry=req.confirm_retry)
        except (QueueRejected,contact_consent.ContactSuppressed) as exc:
            raise HTTPException(status_code=409,detail={"reason":str(exc),"added":added}) from None
        except sqlite3.Error:
            raise HTTPException(status_code=503,detail="queue storage unavailable") from None
        added += 1

    return {"added": added, "queue_size": call_queue.size}


@router.post("/api/queue/callback")
async def schedule_callback(req: QueueCallbackRequest, request: Request):
    """Schedule a callback."""
    check_api_key(request)

    check_contact_allowed(req.phone)
    callback_at = time.time() + (req.hours * 3600)

    deal = deal_repo.get_by_phone(req.phone)
    if not deal:
        deal = Deal(phone=req.phone,scenario=req.scenario,source="queue")
        deal.id = deal_repo.create(deal)
    deal_id = deal.id

    try:
        scheduled = call_queue.schedule_callback(phone=req.phone,callback_at=callback_at,deal_id=deal_id,
                                     scenario=req.scenario,confirm_retry=req.confirm_retry)
        callback_at = scheduled.next_allowed_at or scheduled.scheduled_at or callback_at
    except (QueueRejected,contact_consent.ContactSuppressed) as exc:
        raise HTTPException(status_code=409,detail=str(exc)) from None
    except sqlite3.Error:
        raise HTTPException(status_code=503,detail="queue storage unavailable") from None

    # Update deal
    if deal:
        deal.callback_at = callback_at
        deal.status = DealStatus.CALLBACK_SCHEDULED.value
        deal_repo.update(deal)

    return {"status": "scheduled", "callback_at": callback_at}


# ---------------------------------------------------------------------------
# Stats endpoints
# ---------------------------------------------------------------------------

@router.get("/api/metrics/daily")
async def daily_metrics(date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")):
    import time as _time
    stats = call_repo.get_stats()
    return {
        "total_calls": stats.get("total_calls", 0),
        "answered_calls": stats.get("total_calls", 0),
        "appointments": 0,
        "refusals": 0,
        "callbacks": 0,
        "avg_duration_sec": stats.get("avg_duration_s", 0),
        "date": date or _time.strftime("%Y-%m-%d")
    }


@router.get("/api/stats")
async def get_stats(
    request: Request,
    since: float = Query(0, ge=0, le=4102444800, allow_inf_nan=False, description="Unix timestamp to filter from"),
):
    """Get call statistics."""
    check_api_key(request)
    stats = call_repo.get_stats(since=since)
    stats["queue"] = call_queue.stats
    return stats


# ---------------------------------------------------------------------------
# Deal endpoints
# ---------------------------------------------------------------------------
@router.get("/api/deals")
async def list_deals(
    request: Request,
    status: Optional[DealStatus] = Query(None),
    limit: int = Query(50, ge=1, le=200),
):
    """List deals."""
    check_api_key(request)
    if status:
        deals = deal_repo.get_by_status(status.value, limit=limit)
    else:
        # Return all recent deals
        deals = deal_repo.get_by_status(DealStatus.NEW.value, limit=limit)
    return {"deals": [str(d) for d in deals], "count": len(deals)}


# ---------------------------------------------------------------------------
# Message endpoints
# ---------------------------------------------------------------------------
@router.post("/api/message/send")
async def send_message(req: SendMessageRequest, request: Request):
    """Send a text message via ЧтоCRM."""
    check_api_key(request)
    check_contact_allowed(req.phone)

    channel = req.channel or determine_channel(req.phone)

    msg = WhatCRMMessage(
        phone=req.phone,
        text=req.text,
        channel=channel,
    )

    msg_id = await whatcrm_client.send_message(msg)

    # Record in DB
    deal = deal_repo.get_by_phone(req.phone)
    record = MessageRecord(
        deal_id=deal.id if deal else None,
        channel=channel,
        direction="outbound",
        phone=req.phone,
        text=req.text,
        sent_at=time.time(),
    )
    message_repo.create(record)

    return {"status": "sent", "message_id": msg_id, "channel": channel}


# ---------------------------------------------------------------------------
# Bitrix24 endpoints
# ---------------------------------------------------------------------------
@router.post("/b24/install")
async def b24_install(req: B24InstallRequest, request: Request):
    """Installation secrets belong in a protected JSON body, never in URLs."""
    check_api_key(request)
    try:
        tokens = bitrix_client.handle_install(req.model_dump())
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid Bitrix24 installation parameters") from None
    except OSError:
        raise HTTPException(status_code=503, detail="OAuth storage unavailable") from None
    return {"status": "installed", "domain": tokens.domain}


@router.post("/b24/handler")
async def b24_handler(req: B24EventRequest, request: Request):
    """Validated envelope; incomplete known events never reach external clients."""
    check_api_key(request)
    if req.event == "onAppInstall" and req.data.auth is None:
        raise HTTPException(status_code=422, detail="missing installation authorization")
    if req.event in ("onCrmDealUpdate", "onCrmDealDelete") and req.data.data is None:
        raise HTTPException(status_code=422, detail="missing deal ID")
    try:
        await bitrix_client.handle_event(req.event, req.data.model_dump(exclude_none=True))
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid Bitrix24 event") from None
    except OSError:
        raise HTTPException(status_code=503, detail="CRM storage unavailable") from None
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# ЧтоCRM webhook
# ---------------------------------------------------------------------------
@router.post("/webhook/whatcrm")
async def whatcrm_webhook(req: WhatCRMEvent, request: Request):
    """Handle validated, authenticated incoming messages from ЧтоCRM."""
    check_api_key(request)
    if req.event == "message.received" and req.data is None:
        raise HTTPException(status_code=422, detail="missing message data")
    msg = whatcrm_client.handle_webhook(req.model_dump(exclude_none=True))

    if not msg:
        return {"status": "ignored"}

    # Classify the message
    result = text_classifier.classify(msg.text)

    logger.info("Incoming message: intent=%s confidence=%.2f",
                result.intent.value, result.confidence)

    # Find or create deal
    deal = deal_repo.get_by_phone(msg.phone)

    # Record the message
    record = MessageRecord(
        deal_id=deal.id if deal else None,
        channel=msg.channel,
        direction="inbound",
        phone=msg.phone,
        text=msg.text,
    )
    message_repo.create(record)

    try:
        contact_consent.assert_allowed(msg.phone)
    except contact_consent.ContactSuppressed:
        return {'status': 'processed', 'intent': result.intent.value, 'requires_review': False, 'contact_suppressed': True}
    except (sqlite3.Error, ValueError):
        return {'status': 'processed', 'intent': result.intent.value, 'requires_review': True}

    # Auto-reply if confidence is high enough
    if result.confidence >= 0.5 and result.suggested_action == "auto_reply":
        reply_text = text_classifier.get_auto_reply(result.intent)
        reply = WhatCRMMessage(
            phone=msg.phone,
            text=reply_text,
            channel=msg.channel,
        )
        await whatcrm_client.send_message(reply)

    # A classified request is not an appointment or callback confirmation.
    # Preserve the existing deal stage until an authorized workflow has
    # actually recorded and confirmed an agreed date/time.
    return {"status": "processed", "intent": result.intent.value,
            "requires_review": result.suggested_action == "escalate"}
