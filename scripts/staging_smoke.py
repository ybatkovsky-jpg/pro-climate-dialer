#!/usr/bin/env python3
"""One explicitly authorized internal local STT/LLM/TTS staging call."""
import argparse
import asyncio
import json
import os
import re
import sqlite3
from pathlib import Path
from decimal import Decimal
from contextlib import closing

from core.provider_state_store import ProviderStateStore
from core.latency_metrics import LatencySamples
from core.recording_validation import wav_duration
from core.staging_budget_args import add_budget_arguments, budget_from_args
from core.telephony_contract import validate_staging_config
from scripts.staging_duplex_call import run as run_duplex


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("call", "state", "caller-id", "gateway", "tone-dir", "llm-model", "tts-model", "record-dir"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--esl-port", type=int, default=8021)
    p.add_argument("--voice", default="vivian")
    p.add_argument("--confirm-internal-test", action="store_true")
    p.add_argument("--confirm-commercial-module", action="store_true")
    p.add_argument("--confirm-recording", action="store_true")
    add_budget_arguments(p)
    return p


def preflight(args, env):
    if not (args.confirm_internal_test and args.confirm_commercial_module and args.confirm_recording):
        raise ValueError("explicit internal test, licensed module and recording consent required")
    approved = env.get("STAGING_INTERNAL_PHONE")
    if not approved or ProviderStateStore.normalize_phone(approved) != ProviderStateStore.normalize_phone(args.call):
        raise ValueError("number is not the operator-configured internal test number")
    validate_staging_config(env, caller_id=args.caller_id, gateway=args.gateway, esl_port=args.esl_port)
    budget_from_args(args)
    directory = Path(args.record_dir).resolve(strict=True)
    if not directory.is_dir() or directory.stat().st_mode & 0o077:
        raise ValueError("record directory must be private (0700)")
    if not re.fullmatch(r"/[A-Za-z0-9_./-]+", str(directory)):
        raise ValueError("record directory incompatible with FreeSWITCH command")
    args.record_dir = directory
    args.mode = "local"
    args.scenario = "free"
    args.catalog = False
    args.queue_job = None


def report(state, session, observed):
    latency = LatencySamples()
    for sample in observed.get("ttfa_samples_ms", []):
        latency.add(sample)
    summary = latency.summary()
    start, end = observed.get("answered_monotonic"), observed.get("ended_monotonic")
    duration = max(0, end - start) if start is not None and end is not None else None
    recording = None
    candidate = observed.get("recording_candidate")
    if candidate and not observed.get("recording_error") and duration is not None:
        try:
            if abs(wav_duration(candidate) - duration) <= max(2, duration * .05):
                recording = candidate
        except (OSError, EOFError, ValueError):
            pass
        except Exception:
            pass
    cost = None
    crm = "not_sent"
    if session:
        with closing(sqlite3.connect(Path(state).resolve().as_uri() + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT settled_micro FROM voice_budget_call WHERE session_id=?", (session,)).fetchone()
            if row and row[0] is not None and duration and duration > 0:
                cost = round(float(Decimal(row[0]) * 60 / Decimal(1000000) / Decimal(str(duration))), 6)
        delivery = ProviderStateStore(state).crm_delivery(session)
        if delivery:
            crm = delivery["status"]
    return {
        "ttfa_p50_ms": summary["p50_ms"],
        "ttfa_max_ms": summary["max_ms"],
        "turns": observed.get("turns"),
        "barge_in": observed.get("barge_in"),
        "termination_cause": observed.get("termination_cause", "unconfirmed"),
        "duration_s": round(duration, 3) if duration is not None else None,
        "cost_per_minute_rub": cost,
        "recording_path": recording,
        "bitrix24_status": crm,
    }


async def run(args):
    preflight(args, os.environ)
    observed = {}
    session = await run_duplex(args, observation=observed)
    return report(args.state, session, observed)


def main():
    p = parser()
    args = p.parse_args()
    try:
        result = asyncio.run(run(args))
    except (Exception, KeyboardInterrupt) as exc:
        # Never retry automatically after an uncertain originate.
        print("Smoke stopped:", type(exc).__name__)
        raise SystemExit(2) from None
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
