#!/usr/bin/env python3
"""One explicitly authorized internal local STT/LLM/TTS staging call."""
import argparse
import asyncio
import json
import logging
import os
import re
import sqlite3
import sys
from uuid import UUID
from pathlib import Path
from decimal import Decimal
from contextlib import closing

from core.provider_state_store import ProviderStateStore
from core.latency_metrics import LatencySamples
from core.recording_validation import wav_duration, require_private_directory, validate_private_recording
from core.staging_budget_args import add_budget_arguments, budget_from_args
from core.telephony_contract import validate_staging_config
from scripts.staging_duplex_call import run as run_duplex


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("call", "state", "caller-id", "gateway", "tone-dir", "llm-model", "tts-model", "record-dir"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--esl-port", type=int, default=8021)
    p.add_argument("--voice", default="vivian")
    p.add_argument("--session-artifact", help="new JSON file; defaults to a unique file alongside state DB")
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
        latency.add(sample)
    summary = latency.summary()
    start, end = observed.get("answered_monotonic"), observed.get("ended_monotonic")
    duration = max(0, end - start) if start is not None and end is not None else None
    recording = None
    candidate = observed.get("recording_candidate")
    if candidate and not observed.get("recording_error") and duration is not None:
        try:
            validate = validate_private_recording if os.name == 'posix' else wav_duration
            if abs(validate(candidate) - duration) <= max(2, duration * .05):
                recording = candidate
        except (OSError, EOFError, ValueError):
            pass
        except Exception:
            pass
    cost = None
    crm = "unconfirmed" if failed else "not_sent"
    if session:
        try:
            with closing(sqlite3.connect(Path(state).resolve().as_uri() + "?mode=ro", uri=True)) as db:
                row = db.execute("SELECT settled_micro FROM voice_budget_call WHERE session_id=?", (session,)).fetchone()
                # Zero settlement is not evidence of actual zero billing; no CDR provenance yet.
                if row and row[0] is not None and row[0] > 0 and duration and duration > 0:
                    cost = round(float(Decimal(row[0]) * 60 / Decimal(1000000) / Decimal(str(duration))), 6)
        except (sqlite3.Error, OSError):
            cost = None
        try:
            delivery = ProviderStateStore(state).crm_delivery(session)
            if delivery:
                crm = delivery["status"]
            else:
                crm = "not_sent"
        except (sqlite3.Error, OSError):
            crm = "unconfirmed"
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


def require_supported_live_host():
    # Windows tests exercise the portable orchestration with mocked transport.
    # Until Windows ACL validation and the media host are certified, fail closed.
    if os.name != "posix":
        raise RuntimeError("Live smoke requires a POSIX FreeSWITCH host with verified recording permissions; Windows live execution is unsupported")


def persist_session(path, session):
    """Exclusive durable creation before the originate command; never overwrite."""
    session = str(UUID(session))
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        json.dump({"session_uuid": session}, file)
        file.write("\n")
        file.flush()
        os.fsync(file.fileno())


class SmokeFailure(RuntimeError):
    def __init__(self, result, cause):
        super().__init__(type(cause).__name__)
        self.result = result


async def run(args):
    # Preflight rejects unauthorized requests before any network call.
    preflight(args, os.environ)
    observed = {}
    artifact = getattr(args, "session_artifact", None)
    def remember(session):
        observed["session_uuid"] = str(UUID(session))
        destination = Path(artifact) if artifact else Path(args.state).resolve().parent / (
            "smoke-" + observed["session_uuid"] + ".json")
        persist_session(destination, observed["session_uuid"])
        print("Session artifact: " + str(destination), file=sys.stderr)
    observed["on_session"] = remember
    try:
        session = await run_duplex(args, observation=observed)
        return report(args.state, session, observed)
    except (Exception, KeyboardInterrupt, asyncio.CancelledError) as exc:
        raise SmokeFailure(report(args.state, observed.get("session_uuid"), observed, failed=True), exc) from exc


def main():
    p = parser()
    args = p.parse_args()
    status = 0
    try:
        require_supported_live_host()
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
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    if status:
        raise SystemExit(status)


if __name__ == "__main__":
    main()
