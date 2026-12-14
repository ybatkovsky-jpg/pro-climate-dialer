#!/usr/bin/env python3
"""One explicitly authorized internal local STT/LLM/TTS staging call."""
import argparse
import asyncio
import json
import logging
import math
import os
import re
import sqlite3
import sys
from uuid import UUID
from pathlib import Path
from decimal import Decimal, DecimalException, ROUND_HALF_UP, localcontext
from contextlib import closing

from core.provider_state_store import ProviderStateStore
from core.latency_metrics import LatencySamples
from core.recording_validation import wav_duration, require_private_directory, validate_private_recording
from core.staging_budget_args import add_budget_arguments, budget_from_args
from core.telephony_contract import validate_staging_config
from scripts.staging_duplex_call import run as run_duplex
from core import smoke_crm


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("call", "state", "caller-id", "gateway", "tone-dir", "llm-model", "tts-model", "record-dir"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--esl-port", type=int, default=8021)
    p.add_argument("--voice", default="vivian")
    p.add_argument("--session-artifact", default=os.getenv("ARTIFACT"), help="new JSON file; defaults to a unique file alongside state DB")
    p.add_argument("--output-report", default=os.getenv("REPORT"), help="new private JSON report file; optional stdout copy")
    p.add_argument("--confirm-internal-test", action="store_true")
    p.add_argument("--confirm-commercial-module", action="store_true")
    p.add_argument("--confirm-recording", action="store_true")
    p.add_argument("--crm-portal")
    p.add_argument("--crm-deal-id")
    p.add_argument("--confirm-test-crm", action="store_true")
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
    smoke_crm.approved_target(args, env)
    directory = Path(args.record_dir).absolute()
    if os.name == "posix":
        directory = require_private_directory(directory, create=True)
    else:
        logging.warning("POSIX recording permissions not applicable; non-POSIX smoke is offline/mock-only")
        if not directory.is_dir():
            raise ValueError("record directory must exist")
    args.record_dir = directory
    args.mode = "local"
    args.scenario = "free"
    args.catalog = False
    args.queue_job = None


def report(state, session, observed, *, failed=False):
    latency = LatencySamples()
    for sample in observed.get("ttfa_samples_ms", []):
        try:
            if type(sample) in (int, float):
                latency.add(sample)
        except (ValueError, OverflowError):
            continue
    summary = latency.summary()
    start, end = observed.get("answered_monotonic"), observed.get("ended_monotonic")
    duration = (end - start if type(start) in (int, float) and type(end) in (int, float)
                and math.isfinite(start) and math.isfinite(end) and 0 <= start <= end else None)
    recording = None
    candidate = observed.get("recording_candidate")
    if (candidate and session and Path(candidate).name == str(session) + ".wav"
            and not observed.get("recording_error") and duration is not None):
        try:
            validate = validate_private_recording if os.name == 'posix' else wav_duration
            if abs(validate(candidate) - duration) <= max(2, duration * .05):
                recording = str(candidate)
        except (OSError, EOFError, ValueError):
            pass
        except Exception:
            pass
    cost = None
    crm = "unconfirmed" if failed else "not_sent"
    if session:
        try:
            from core.private_storage import private_database
            with closing(sqlite3.connect(private_database(state).as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute("""SELECT c.confirmed_micro,c.duration_ms,c.evidence_json
                    FROM voice_cost_session c JOIN voice_budget_call b ON b.session_id=c.session_id
                    WHERE c.session_id=? AND c.terminal=1 AND c.status='confirmed'
                      AND c.confirmed_micro=b.settled_micro""",
                    (session,)).fetchone()
                if row and row[0] is not None and row[1] and row[1] > 0 and row[2]:
                    evidence = json.loads(row[2])
                    # No estimate, legacy settlement, or monotonic duration substitutes for CDR.
                    cdr = next((m for m in evidence["meters"] if m["meter"] == "telephony"
                                and m["unit"] == "ms" and m["count"] == row[1]
                                and m["charged_micro"] is not None and m["source_id"]), None)
                    if cdr:
                        with localcontext() as ctx:
                            ctx.prec = 48
                            rate = Decimal(row[0]) * 60 / Decimal(1000) / Decimal(row[1])
                            # Numeric JSON presentation only; settlement remains integer micro-RUB.
                            cost = float(rate.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP))
        except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, DecimalException):
            cost = None
        try:
            delivery = smoke_crm.state(ProviderStateStore(state), session)
            if delivery:
                crm = "confirmed" if delivery == "confirmed" else "unconfirmed"
            else:
                crm = "unconfirmed" if observed.get("crm_requested") else "not_sent"
        except (sqlite3.Error, OSError, ValueError):
            crm = "unconfirmed"
    def counter(key):
        value = observed.get(key)
        return value if type(value) is int and value >= 0 else None
    cause = observed.get("termination_cause")
    if not isinstance(cause, str) or not re.fullmatch(r"[A-Z_]{1,64}", cause):
        cause = "unconfirmed"
    return {
        "ttfa_p50_ms": summary["p50_ms"],
        "ttfa_max_ms": summary["max_ms"],
        "turns": counter("turns"),
        "barge_in": counter("barge_in"),
        "termination_cause": cause,
        "duration_s": round(duration, 3) if duration is not None else None,
        "cost_per_minute_rub": cost,
        "recording_path": recording,
        "bitrix24_status": crm,
    }


def require_supported_live_host():
    # Windows tests exercise the portable orchestration with mocked transport.
    # Until Windows ACL validation and the media host are certified, fail closed.
    if os.name != "posix":
        raise RuntimeError("Live smoke requires a POSIX FreeSWITCH host with verified recording permissions; Windows live execution is unsupported")


def persist_session(path, session):
    """Exclusive durable creation before the originate command; never overwrite."""
    session = str(UUID(session))
    from core.private_storage import write_json
    write_json(path, {"session_uuid": session})


class SmokeFailure(RuntimeError):
    def __init__(self, result, cause):
        super().__init__(type(cause).__name__)
        self.result = result


async def run(args):
    # Preflight rejects unauthorized requests before any network call.
    preflight(args, os.environ)
    observed = {"crm_requested": smoke_crm.approved_target(args, os.environ) is not None}
    artifact = getattr(args, "session_artifact", None)
    def remember(session):
        observed["session_uuid"] = str(UUID(session))
        destination = Path(artifact) if artifact else Path(args.state).resolve().parent / (
            "smoke-" + observed["session_uuid"] + ".json")
        persist_session(destination, observed["session_uuid"])
        smoke_crm.authorize_session(ProviderStateStore(args.state), session, args, os.environ)
        print("Session artifact saved", file=sys.stderr)
    observed["on_session"] = remember
    try:
        session = await run_duplex(args, observation=observed)
        if observed["crm_requested"]:
            from middleware.bitrix import Bitrix24Client
            client = Bitrix24Client()
            try:
                await smoke_crm.deliver(ProviderStateStore(args.state), client, session, args, os.environ)
            finally:
                await client.close()
        return report(args.state, session, observed)
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as exc:
        raise SmokeFailure(report(args.state, observed.get("session_uuid"), observed, failed=True), exc) from exc


def main():
    p = parser()
    try:
        args = p.parse_args()
    except SystemExit as exc:
        if exc.code:
            print(json.dumps(report(None, None, {}, failed=True), ensure_ascii=False, allow_nan=False))
        raise
    status = 0
    try:
        require_supported_live_host()
        os.umask(0o077)
        if args.output_report:
            from core.private_storage import private_parent
            target = private_parent(args.output_report, create=True)
            if target.exists():
                raise ValueError("report path already exists")
        result = asyncio.run(run(args))
    except SmokeFailure as exc:
        result = exc.result
        print("Smoke stopped: " + str(exc), file=sys.stderr)
        status = 2
    except (Exception, KeyboardInterrupt) as exc:
        result = report(args.state, None, {}, failed=True)
        print("Smoke stopped: " + str(exc) if isinstance(exc, RuntimeError) and
              str(exc).startswith("Live smoke requires") else "Smoke stopped: " + type(exc).__name__, file=sys.stderr)
        status = 2
    if args.output_report:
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
