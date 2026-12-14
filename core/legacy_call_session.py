"""Single authorized staging call using the existing v8 handler.

The listener and originator share one process and an explicit durable slot.
An uncertain command, missing terminal event or interrupted cleanup keeps the
slot occupied. This is not a production queue or a verified media route.
"""
import asyncio
import re
from uuid import uuid4, UUID

PROFILE = "legacy_v8"
REVISION = "isolated-staging-v1"


async def run_one_call(esl, store, phone, caller_id, gateway, handler_factory,
                       *, timeout_s=180, profile_id=PROFILE, revision=REVISION,
                       budget_hold=None, prepare=None, queue_job=None):
    if not isinstance(phone, str) or not re.fullmatch(r"\+?[0-9]{10,15}", phone):
        raise ValueError("explicit test telephone number required")
    if not re.fullmatch(r"\+?[0-9]{10,15}", caller_id) or not re.fullmatch(r"[A-Za-z0-9_-]+", gateway):
        raise ValueError("invalid SIP configuration")
    if not 0 < timeout_s <= 300:
        raise ValueError("invalid call deadline")

    if not isinstance(profile_id, str) or not profile_id or not isinstance(revision, str) or not revision:
        raise ValueError("profile identity required")
    session_uuid = str(uuid4())
    reservation = (session_uuid, profile_id, revision)
    # Reserve durably before any originate command. Keep database operations
    # outside the event loop; no concurrent call can claim this slot.
    def reserve():
        with store.transaction(contact_phone=phone, budget_hold=budget_hold, queue_job=queue_job) as state:
            if state.active is not None:
                raise RuntimeError("unreconciled call reservation")
            if profile_id in state.blocked:
                raise RuntimeError("legacy profile quarantined")
            state.active = reservation

    def release():
        with store.transaction(terminal_confirmed=True) as state:
            if state.active != reservation:
                raise RuntimeError("call reservation changed")
            state.active = None

    await asyncio.to_thread(reserve)
    # A paid provider may charge even if no SIP call is placed. Preserve both
    # holds if preparation fails or is interrupted; require reconciliation.
    if prepare is not None:
        async with asyncio.timeout(30):
            await prepare(session_uuid)
    if queue_job is not None:
        await asyncio.to_thread(store.verify_queued_originate, queue_job, session_uuid)
    command = (
        "originate "
        f"{{origination_uuid={session_uuid},AI_Call=1,"
        f"origination_caller_id_number={caller_id},"
        "origination_caller_id_name=ProKlimat,return_ring_ready=true,originate_timeout=25}"
        f"sofia/gateway/{gateway}/{phone} &park()"
    )
    originate = asyncio.create_task(esl.api(command))
    handler = None
    task = None
    terminal = False
    acknowledged = False
    cancelled_for_terminal = False
    try:
        async with asyncio.timeout(timeout_s):
            while True:
                if not acknowledged and originate.done():
                    response = originate.result().strip().split()
                    if len(response) != 2 or response[0] != "+OK":
                        raise ConnectionError("originate not confirmed")
                    try:
                        actual_uuid = str(UUID(response[1]))
                    except ValueError:
                        raise ConnectionError("originate UUID missing") from None
                    if actual_uuid != session_uuid:
                        raise ConnectionError("originate UUID mismatch")
                    acknowledged = True

                if task is not None and task.done():
                    if task.cancelled():
                        if not cancelled_for_terminal:
                            raise RuntimeError("handler cancelled unexpectedly")
                    else:
                        task.result()
                if acknowledged and terminal and (task is None or task.done()):
                    await asyncio.to_thread(release)
                    return session_uuid

                event = await esl.read_event(timeout=0.25)
                if not event or event.get("Unique-ID") != session_uuid:
                    continue
                name = event.get("Event-Name")
                if name in ("CHANNEL_HANGUP", "CHANNEL_DESTROY"):
                    terminal = True
                    if handler is not None:
                        handler.mark_ended()
                    if task is not None and not task.done() and not cancelled_for_terminal:
                        cancelled_for_terminal = True
                        task.cancel()
                elif (name == "CHANNEL_ANSWER" and not terminal and task is None
                      and event.get("Call-Direction") == "outbound"
                      and event.get("variable_AI_Call") == "1"):
                    handler = handler_factory(session_uuid)
                    task = asyncio.create_task(handler.run())
    finally:
        # Never free the durable slot here: cancellation is not a terminal event.
        # Close task resources without issuing a new originate.
        if terminal and handler is not None:
            handler.mark_ended()
        if task is not None and not task.done():
            if not cancelled_for_terminal:
                task.cancel()
        if not originate.done():
            originate.cancel()
        pending = [x for x in (originate, task) if x is not None]
        if pending:
            # A bounded wait avoids hanging indefinitely on provider cleanup.
            done, _ = await asyncio.wait(pending, timeout=5)
            for item in done:
                if not item.cancelled():
                    item.exception()
