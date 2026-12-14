#!/usr/bin/env python3
"""Read-only commercial service acceptance tool, no calls, orders or CRM writes.

The operator supplies a real SKU and/or a completed technical calculation JSON.
No guessed defaults. Network requests require explicit opt-in. A combined
estimate can be explicitly attached to a local completed test call.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path

from core.commercial_sources import CatalogClient, InstallationClient, preliminary_total


async def run(args):
    if args.sku and not args.installation_json:
        client = CatalogClient(os.environ.get("MP_CATALOG_URL"),
                               os.environ.get("MP_CATALOG_SERVICE_TOKEN"))
        return await client.price_by_sku(args.sku)
    path = Path(args.installation_json)
    with path.open("rb") as source:
        raw = source.read(16385)
    if len(raw) > 16384:
        raise ValueError("input too large")
    client = InstallationClient(os.environ.get("PROKLIMAT_API_URL"),
                                os.environ.get("PROKLIMAT_API_TOKEN"))
    parameters = json.loads(raw)
    if not args.sku:
        return await client.calculate(parameters)
    catalog = CatalogClient(os.environ.get("MP_CATALOG_URL"),
                            os.environ.get("MP_CATALOG_SERVICE_TOKEN"))
    store = None
    if args.save_draft:
        from core.provider_state_store import ProviderStateStore
        store = ProviderStateStore(args.state)
        await asyncio.to_thread(store.require_quote_target, args.save_draft)
    quote = await preliminary_total(catalog, client, args.sku, parameters)
    if store is not None:
        await asyncio.to_thread(store.save_preliminary_total,
                                args.save_draft, quote, parameters)
    return {**quote, "saved_local_draft": store is not None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sku")
    parser.add_argument("--installation-json")
    parser.add_argument("--save-draft", metavar="SESSION_UUID",
                        help="attach or replace local review-only draft for a completed qualified test call")
    parser.add_argument("--state", help="private staging SQLite database")
    parser.add_argument("--confirm-technical-input", action="store_true",
                        help="operator confirms SKU choice, pipe compatibility and all technical parameters")
    parser.add_argument("--confirm-read-only", action="store_true")
    args = parser.parse_args()
    if not (args.sku or args.installation_json):
        parser.error("SKU and/or installation JSON required")
    if args.installation_json and args.sku and not args.confirm_technical_input:
        parser.error("combined estimate requires confirmed technical input")
    if args.save_draft and not (args.state and args.sku and args.installation_json):
        parser.error("saving a draft requires state, SKU and installation JSON")
    if args.state and not args.save_draft:
        parser.error("--state requires --save-draft")
    if not args.confirm_read_only:
        parser.error("explicit read-only request confirmation required")
    try:
        result = asyncio.run(run(args))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except Exception as exc:
        print("Commercial check failed:", type(exc).__name__)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
