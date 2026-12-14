#!/usr/bin/env python3
"""Read-only commercial service acceptance tool, no calls, orders or CRM writes.

The operator supplies a real SKU or a completed technical calculation JSON.
No guessed defaults. Network requests require explicit opt-in.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path

from core.commercial_sources import CatalogClient, InstallationClient


async def run(args):
    if args.sku:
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
    return await client.calculate(json.loads(raw))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--sku")
    action.add_argument("--installation-json")
    parser.add_argument("--confirm-read-only", action="store_true")
    args = parser.parse_args()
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
