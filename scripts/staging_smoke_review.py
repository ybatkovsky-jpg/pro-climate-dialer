#!/usr/bin/env python3
"""Refresh a saved smoke report from reconciled evidence, without another call."""
import argparse
import asyncio
import json
import math
import os
import re
import sys
from pathlib import Path
from uuid import UUID

from core import smoke_crm
from core.provider_state_store import ProviderStateStore
from scripts.staging_smoke import report


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", required=True)
    p.add_argument("--session-artifact", required=True)
    p.add_argument("--report-file", required=True)
    p.add_argument("--output-report", default=os.getenv("RECONCILED_REPORT"))
    p.add_argument("--crm-portal")
    p.add_argument("--crm-deal-id")
    p.add_argument("--confirm-test-crm", action="store_true")
    p.add_argument("--crm-comment-id")
    return p


async def run(args):
    from core.private_storage import read_json
    artifact = read_json(args.session_artifact)
    if not isinstance(artifact, dict) or set(artifact) != {"session_uuid"}:
        raise ValueError("invalid smoke session artifact")
    uid = str(UUID(artifact["session_uuid"]))
    previous = read_json(args.report_file)
    if not isinstance(previous, dict) or set(previous) != set(report(None, None, {})):
        raise ValueError("exact nine-field smoke report required")
    for key in ("ttfa_p50_ms", "ttfa_max_ms", "duration_s"):
        value = previous[key]
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
            raise ValueError("invalid smoke metric")
    for key in ("turns", "barge_in"):
        value = previous[key]
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError("invalid smoke count")
    cause = previous["termination_cause"]
    if cause != "unconfirmed" and (not isinstance(cause, str) or not re.fullmatch(r"[A-Z_]{1,64}", cause)):
        raise ValueError("invalid termination cause")
    recording = previous["recording_path"]
    if recording is not None and (not isinstance(recording, str) or Path(recording).name != uid + ".wav"):
        raise ValueError("recording does not match smoke session")
    if previous["bitrix24_status"] not in ("not_sent", "unconfirmed", "confirmed"):
        raise ValueError("invalid smoke CRM status")
    target = smoke_crm.approved_target(args, os.environ)
    if target is not None or args.crm_comment_id is not None:
        if target is None or args.crm_comment_id is None:
            raise ValueError("explicit test CRM authorization and known comment ID required")
        from middleware.bitrix import Bitrix24Client
        client = Bitrix24Client()
        try:
            await smoke_crm.reconcile(ProviderStateStore(args.state), client, uid, args, os.environ, args.crm_comment_id)
        finally:
            await client.close()
    fresh = report(args.state, uid, {"crm_requested": previous["bitrix24_status"] != "not_sent" or target is not None})
    previous["cost_per_minute_rub"] = fresh["cost_per_minute_rub"]
    previous["bitrix24_status"] = fresh["bitrix24_status"]
    return previous


def main():
    try:
        args = parser().parse_args()
        os.umask(0o077)
        result = asyncio.run(run(args))
        status = 0
    except SystemExit as exc:
        if exc.code:
            print(json.dumps(report(None, None, {}, failed=True), ensure_ascii=False, allow_nan=False))
        raise
    except (Exception, KeyboardInterrupt) as exc:
        print("Smoke review stopped: " + type(exc).__name__, file=sys.stderr)
        result = report(None, None, {}, failed=True)
        status = 2
    if getattr(locals().get("args"), "output_report", None):
        from core.private_storage import write_json
        try:
            write_json(args.output_report, result)
        except (OSError, ValueError):
            print("Private report write failed", file=sys.stderr)
            status = 2
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    if status:
        raise SystemExit(status)


if __name__ == "__main__":
    main()
