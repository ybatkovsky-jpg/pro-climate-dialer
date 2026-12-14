"""Middleware-only ESL routing: no events may adopt or mutate a foreign call."""
from core.call_handler import get_active_handler
from . import outbound_session


def bind(client):
    def scope(uid):
        handler = get_active_handler()
        if handler is None or uid != handler.call_id or handler._remote_terminal:
            return False
        slot = outbound_session.current()
        return bool(slot and slot["session_uuid"] == uid and slot["phase"] != "terminal")

    async def answer(event):
        uid = event["uuid"]
        if not scope(uid):
            return
        headers = event["headers"]
        if headers.get("Call-Direction") != "outbound" or headers.get("variable_AI_Call") != "1":
            return
        handler = get_active_handler()
        if handler is not None and handler.call_id == uid:
            await handler.start(uid)

    async def hangup(event):
        uid = event["uuid"]
        if not scope(uid):
            return
        handler = get_active_handler()
        if handler is None or handler.call_id != uid:
            return
        await handler.handle_hangup_event(event["hangup_cause"])
        if not handler._running:
            # The answered path owns teardown; before answer no run exists.
            if not handler.metrics.answered_at:
                await handler._cleanup()

    client.set_event_scope(scope)
    # Bind once per client, including repeated app startup.
    if not getattr(client, "_middleware_events_bound", False):
        client.on("CHANNEL_ANSWER", answer)
        client.on("CHANNEL_HANGUP", hangup)
        client._middleware_events_bound = True
