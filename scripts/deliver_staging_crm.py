#!/usr/bin/env python3
"""Explicit test-only delivery to one existing CRM deal; never dials a number."""
import argparse
import asyncio
import json
import os

from core.provider_state_store import ProviderStateStore
from core.crm_delivery import deliver, reconcile, comment_text


async def run(args):
    store = ProviderStateStore(args.state)
    if args.status:
        row = store.crm_delivery(args.session)
        if row:
            row.pop("comment", None)
        return row or {"status": "not_claimed"}
    if args.preview:
        material = store.crm_material(args.session)
        return {"comment": comment_text(args.session, material), "sent": False}
    from middleware.bitrix import Bitrix24Client
    client = Bitrix24Client()
    portal = os.environ.get("DIALER_B24_PORTAL")
    try:
        if args.reconcile_comment:
            return await reconcile(store, client, args.session, portal, args.reconcile_comment)
        return await deliver(store, client, args.session, portal, args.deal)
    finally:
        await client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True)
    parser.add_argument("--session", required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--preview", action="store_true")
    action.add_argument("--status", action="store_true")
    action.add_argument("--deal", help="explicit existing authorized TEST deal ID")
    action.add_argument("--reconcile-comment", help="existing remote comment ID, read-only")
    parser.add_argument("--confirm-test-crm-write", action="store_true")
    args = parser.parse_args()
    if args.deal and not args.confirm_test_crm_write:
        parser.error("explicit test CRM write confirmation required")
    try:
        print(json.dumps(asyncio.run(run(args)), ensure_ascii=False, indent=2))
    except Exception as exc:
        print("CRM staging stopped:", type(exc).__name__, "; inspect status before any retry")
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
