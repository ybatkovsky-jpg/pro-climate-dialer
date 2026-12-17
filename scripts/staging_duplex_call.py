#!/usr/bin/env python3
"""Explicit internal-number staging call through commercial mod_audio_stream.

Run on the isolated Linux FreeSWITCH host with providers on the same host.
No CRM, queue, auto-dial, downloads, or production service changes.
"""
import argparse
import asyncio
import json
import os
from pathlib import Path
from datetime import datetime
from decimal import Decimal
from contextlib import AsyncExitStack

from core.duplex_conversation import duplex_conversation
from core.freeswitch_media import MediaBridge
from core.legacy_call_session import run_one_call
from core.legacy_esl import LegacyESLClient
from core.provider_state_store import ProviderStateStore
from core.telephony_contract import validate_staging_config
from core.recording_validation import require_private_directory, prepare_recording, recording_ack
from core.staging_budget_args import add_budget_arguments, budget_from_args
from core.provider_contract import validate_profile, failure_reason, ProviderFailure
from core.do_not_call import add_number, is_blocked


async def audio_probe(media):
    # An audible test tone followed by a short echo of the test subscriber.
    # This proves the path only on real hardware, not model quality.
    import numpy as np
    tone = (2500 * np.sin(2 * np.pi * 440 * np.arange(3200) / 8000)).astype("<i2").tobytes()
    for offset in range(0, len(tone), 320):
        await media.write(tone[offset:offset+320])
        await media.receive()
    for _ in range(200):
        await media.write(await media.receive())
    return {"mode": "tone_and_echo", "frames_in": media.frames_in, "frames_out": media.frames_out}


async def run(args, *, observation=None):
    budget_hold = budget_from_args(args)
    # CLI live calls require a dated tariff; low-level offline mocks retain legacy admission.
    versioned = getattr(args, 'confirm_internal_test', False) or os.getenv('DIALER_REQUIRE_VERSIONED_TARIFF')=='1'
    mode = args.mode  # immutable selection for the entire call
    if mode not in ('local', 'yandex', 'probe'):
        raise ValueError('unknown provider profile')
    if mode == 'yandex' and not getattr(args, 'confirm_paid_cloud', False):
        raise ValueError('explicit paid cloud confirmation required')
    do_not_call_file = Path(
        getattr(args, 'do_not_call_file', None)
        or Path(args.state).with_suffix('.do-not-call.json')
    )
    if getattr(args, "call", None) and is_blocked(do_not_call_file, args.call):
        raise RuntimeError('number is in the do-not-call list')
    prompt = None
    prompt_file = getattr(args, 'prompt_file', None)
    if prompt_file:
        if mode != 'yandex':
            raise ValueError('--prompt-file is only supported for --mode yandex')
        prompt = Path(prompt_file).read_text(encoding='utf-8')
        if not prompt.strip() or len(prompt) > 64_000:
            raise ValueError('prompt file must contain 1-64000 characters')
    password = validate_staging_config(os.environ, caller_id=args.caller_id,
                                       gateway=args.gateway, esl_port=args.esl_port)
    if observation is not None:
        require_private_directory(args.record_dir, create=True)
    store = ProviderStateStore(args.state)
    # Preflight before dialing. Missing database is an explicit error.
    with store.transaction() as state:
        if state.active:
            raise RuntimeError("unreconciled session")
    catalog = None
    if args.catalog:
        from core.commercial_sources import CatalogClient
        catalog = CatalogClient(os.environ.get("MP_CATALOG_URL"), os.environ.get("MP_CATALOG_SERVICE_TOKEN"))
    providers = None
    yandex = None
    yandex_ws = None
    if mode == "yandex":
        folder = os.environ.get("YC_REALTIME_FOLDER_ID") or os.environ.get("YC_FOLDER_ID")
        if getattr(args, "dialogue", "prompt") == "aurora":
            from core.aurora_dialogue import AuroraDialogue
            from core.aurora_yandex import AuroraYandex
            yandex = AuroraYandex(
                folder,
                os.environ.get("YC_REALTIME_API_KEY"),
                args.yandex_model, args.yandex_voice,
                dialogue=AuroraDialogue(number_source=getattr(args, "number_source", "") or ""),
            )
        else:
            from core.yandex_duplex import YandexDuplex
            yandex = YandexDuplex(
                folder,
                os.environ.get("YC_REALTIME_API_KEY"),
                args.yandex_model, args.yandex_voice,
                instructions=prompt,
                echo_guard=True,
                end_call_tool=bool(prompt),
            )
    if mode == "local":
        from tone.pipeline import StreamingCTCPipeline
        from core.tone_streaming import ToneStreamingSTT
        from core.ollama_streaming import OllamaStreamingLLM
        from core.qwen_omni_tts import QwenOmniStreamingTTS
        from core.pcm_resampler import TelephoneTTS
        from core.voice_usage import UsageLedger
        from types import SimpleNamespace
        from scripts.local_voice_preflight import preflight
        # Inventory is necessary, not sufficient, for a real call.
        check = await preflight(SimpleNamespace(
            tone_dir=args.tone_dir, llm_model=args.llm_model, tts_model=args.tts_model,
            ollama_port=11434, tts_port=8091))
        if not check["prerequisites_present"]:
            for name in ("ollama", "tts"):
                reason = check.get(name, {}).get("reason")
                if reason in ("http_401", "http_403", "http_429"):
                    from core.provider_contract import http_failure
                    raise http_failure(name, int(reason[5:]), name)
            raise ProviderFailure("local", "provider_preflight_failed")
        pipeline = await asyncio.to_thread(StreamingCTCPipeline.from_local, Path(args.tone_dir))
        usage = UsageLedger()
        providers = (
            ToneStreamingSTT(pipeline, usage=usage),
            OllamaStreamingLLM(args.llm_model,
                "Ты автоматический голосовой помощник Про Климат. "
                "Говори по-русски кратко, не выдумывай цены, скидки или наличие. "
                "Это испытание, не принимай заказы.", usage=usage, safe_speech=True),
            TelephoneTTS(QwenOmniStreamingTTS(args.tts_model, args.voice, usage=usage)),
        )

    validate_profile(mode, (yandex,) if yandex is not None else (providers or ()))
    if observation is not None:
        observation['provider_profile'] = mode
    # Explicit mode is immutable for this invocation; no fallback or retry here.
    esl = LegacyESLClient("127.0.0.1", args.esl_port, password, timeout=35)
    class Handler:
        def __init__(self, uuid):
            self.uuid = uuid
            self.media = MediaBridge(esl, uuid)
            self.terminal = False
            self.recording_path = None

        def mark_ended(self):
            self.terminal = True
            self.media.mark_terminal()

        async def run(self):
            primary = None
            try:
                if observation is not None:
                    # FreeSWITCH records both legs, not a synthetic PCM file.
                    try:
                        path = str(prepare_recording(args.record_dir, self.uuid))
                        reply = await esl.api(f"uuid_record {self.uuid} start {path}")
                        if recording_ack(reply):
                            self.recording_path = path
                            observation["recording_candidate"] = path
                        else:
                            observation["recording_error"] = "start_not_acknowledged"
                    except asyncio.CancelledError:
                        observation["recording_error"] = "recording_start_cancelled"
                        raise
                    except Exception as exc:
                        observation["recording_error"] = type(exc).__name__
                if yandex is not None:
                    # Cloud session is already configured before originate.
                    if yandex_ws is None or yandex_ws.closed:
                        raise ConnectionError("preconfigured Yandex session unavailable")
                    await self.media.listen()
                    await self.media.start()
                    try:
                        await yandex.converse(yandex_ws, self.media)
                    finally:
                        print(json.dumps(getattr(yandex, "last_metrics", {}),
                                         ensure_ascii=False), flush=True)
                    if yandex.ended_outcome:
                        if getattr(yandex, "last_opt_out", False):
                            await asyncio.to_thread(
                                add_number, do_not_call_file, args.call
                            )
                        await asyncio.sleep(0.2)
                        reply = await esl.api(f"uuid_kill {self.uuid}")
                        if not reply.strip().startswith("+OK"):
                            raise ConnectionError("hangup not acknowledged")
                        self.terminal = True
                        self.media.mark_terminal()
                else:
                    await self.media.listen()
                    await self.media.start()
                    if providers is None:
                        result = await audio_probe(self.media)
                    else:
                        dialogue = None
                        if args.scenario == "qualification":
                            from core.sales_dialogue import QualificationDialogue
                            async def persist(snapshot):
                                await asyncio.to_thread(store.save_sales_snapshot,
                                                        self.uuid, args.call, snapshot)
                            dialogue = QualificationDialogue(persist=persist, catalog=catalog)
                            await dialogue.save()
                        result = await duplex_conversation(self.media, *providers, dialogue=dialogue, observation=observation)
                        result["usage"] = usage.snapshot()
                    if observation is None:
                        print(json.dumps(result, ensure_ascii=False), flush=True)
            except BaseException as exc:
                primary = exc
                if observation is not None:
                    observation["provider_failure"] = failure_reason(exc)
                raise
            finally:
                try:
                    await self._finish()
                except Exception as cleanup:
                    if observation is not None:
                        observation.setdefault("cleanup_errors", []).append(type(cleanup).__name__)
                    if primary is None:
                        raise
                    from core.pipeline_diagnostics import record_secondary_failure
                    record_secondary_failure(primary, "staging_teardown", cleanup)

        async def _finish(self):
            try:
                try:
                    if self.recording_path and not self.terminal:
                        path, self.recording_path = self.recording_path, None
                        reply = await esl.api(f"uuid_record {self.uuid} stop {path}")
                        if not recording_ack(reply):
                            observation["recording_error"] = "stop_not_acknowledged"
                except asyncio.CancelledError:
                    observation["recording_error"] = "recording_stop_cancelled"
                    raise
                except Exception as exc:
                    observation["recording_error"] = type(exc).__name__
                finally:
                    await self.media.close(terminal_confirmed=self.terminal)
            finally:
                if not self.terminal:
                    response = await esl.api(f"uuid_kill {self.uuid}")
                    if not response.strip().startswith("+OK"):
                        raise ConnectionError("hangup not acknowledged")

    try:
        await esl.connect()
        module = await esl.api("module_exists mod_audio_stream")
        if module.strip() != "true":
            raise RuntimeError("mod_audio_stream not loaded")
        # Presence does not prove edition, licensing or actual playback.
        await esl.subscribe_events()
        async with AsyncExitStack() as stack:
            async def prepare(session_uuid):
                nonlocal yandex_ws
                if yandex is not None:
                    # The cost hold and SIP slot exist before paid setup.
                    # Failed preparation retains them for reconciliation.
                    try:
                        yandex_ws = await stack.enter_async_context(yandex.connect())
                    except Exception as exc:
                        if observation is not None:
                            observation['provider_failure'] = failure_reason(exc)
                        raise
            session = await run_one_call(
                esl, store, args.call, args.caller_id, args.gateway, Handler,
                timeout_s=180, profile_id="duplex_" + mode, revision="mod-audio-stream-1.1.0-staging",
                budget_hold=budget_hold, prepare=prepare, queue_job=args.queue_job, observation=observation,
                effective_at=int(__import__('time').time()) if versioned else None,
            )
            if versioned:
                from core.voice_accounting import observe
                from core.voice_budget import VoiceBudget
                with VoiceBudget(args.state)._transaction() as db:
                    observe(db,session,None,usage.snapshot() if providers is not None else None)
            if observation is None:
                print("confirmed_terminal_session=" + session)
            return session
    finally:
        esl.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--init-state", action="store_true")
    action.add_argument("--status", action="store_true")
    action.add_argument("--result", metavar="SESSION_UUID", help="read redacted persisted qualification result")
    action.add_argument("--call", metavar="AUTHORIZED_TEST_PHONE")
    action.add_argument("--queue-add", metavar="AUTHORIZED_TEST_PHONE")
    action.add_argument("--queue-next", action="store_true", help="explicitly run one due job for selected mode")
    action.add_argument("--queue-status", action="store_true")
    action.add_argument("--queue-cancel", metavar="JOB_UUID")
    parser.add_argument("--not-before", help="ISO 8601 date and time with offset")
    parser.add_argument("--expires-at", help="ISO 8601 authorization deadline with offset")
    parser.add_argument("--state", required=True)
    add_budget_arguments(parser)
    parser.add_argument("--confirm-internal-test", action="store_true")
    module = parser.add_mutually_exclusive_group()
    module.add_argument("--confirm-commercial-module", action="store_true")
    module.add_argument("--confirm-community-module", action="store_true",
                        help="explicitly use the Community Edition of mod_audio_stream")
    parser.add_argument("--mode", choices=["probe", "local", "yandex"], default="probe")
    parser.add_argument("--scenario", choices=["free", "qualification"], default="free",
                        help="local speech benchmark or conservative scripted qualification")
    parser.add_argument("--catalog", action="store_true", help="enable explicit read-only SKU lookup via configured catalog")
    parser.add_argument("--caller-id")
    parser.add_argument("--gateway")
    parser.add_argument("--esl-port", type=int, default=8021)
    parser.add_argument("--record-dir",
                        help="absolute private 0700 directory for a WAV call recording")
    parser.add_argument("--tone-dir")
    parser.add_argument("--llm-model")
    parser.add_argument("--tts-model")
    parser.add_argument("--voice", default="vivian")
    parser.add_argument("--yandex-model", help="explicit Realtime model, e.g. speech-realtime-max-tts-live/latest")
    parser.add_argument("--yandex-voice", help="voice compatible with selected Yandex model")
    parser.add_argument("--prompt-file", help="UTF-8 system prompt file for --mode yandex")
    parser.add_argument("--dialogue", choices=["prompt", "aurora"], default="prompt",
                        help="yandex dialogue controller; aurora uses deterministic stages")
    parser.add_argument("--number-source",
                        help="truthful answer to 'where did you get my number?' for --dialogue aurora")
    parser.add_argument("--do-not-call-file",
                        help="private JSON suppression list; defaults to <state>.do-not-call.json")
    parser.add_argument("--confirm-paid-cloud", action="store_true", help="authorize paid Yandex session with test audio")
    args = parser.parse_args()
    store = ProviderStateStore(args.state)
    if args.init_state:
        store.initialize()
        return
    if args.status:
        with store.transaction() as state:
            print("reserved_session=" + (state.active[0] if state.active else "none"))
        return
    if args.result:
        result = store.sales_result(args.result)
        if result is None:
            parser.error("result not found")
        result["snapshot"].pop("answers", None)
        result["snapshot"].pop("catalog_observation", None)
        print(json.dumps(result, ensure_ascii=False))
        return
    args.queue_job = None
    if args.queue_status:
        print(json.dumps(store.queue_status(), ensure_ascii=False))
        return
    if args.queue_cancel:
        store.cancel_test_call(args.queue_cancel)
        print("cancelled")
        return
    if args.queue_add:
        if not (args.confirm_internal_test and args.not_before and args.expires_at):
            parser.error("explicit test confirmation and authorization window required")
        try:
            def timestamp(value):
                dt = datetime.fromisoformat(value)
                if dt.utcoffset() is None:
                    raise ValueError("timezone offset required")
                return int(dt.timestamp())
            job = store.enqueue_test_call(args.queue_add, "duplex_" + args.mode,
                budget_from_args(args), timestamp(args.not_before), timestamp(args.expires_at))
        except Exception as exc:
            print("Queue admission stopped:", type(exc).__name__)
            raise SystemExit(2) from None
        print(json.dumps({"job_id": job, "status": "pending"}))
        return
    if args.queue_next:
        if any((args.budget_period, args.tariff_revision, args.reserve_rub)):
            parser.error("queued budget is fixed at admission")
        job = store.next_test_call("duplex_" + args.mode)
        if job is None:
            print("no eligible job")
            return
        args.call = job["phone"]
        args.queue_job = job["job_id"]
        args.budget_period, args.tariff_revision, ceiling = job["budget_hold"]
        args.reserve_rub = format(Decimal(ceiling) / 1000000, "f")
    if not (args.confirm_internal_test and
            (args.confirm_commercial_module or args.confirm_community_module) and
            args.caller_id and args.gateway):
        parser.error("explicit internal test, module confirmation, caller ID and gateway required")
    if not 1 <= args.esl_port <= 65535:
        parser.error("invalid ESL port")
    if args.catalog and args.scenario != "qualification":
        parser.error("--catalog requires qualification scenario")
    if args.scenario != "free" and args.mode != "local":
        parser.error("qualification is only wired for the local profile")
    if args.mode == "yandex" and not all((args.yandex_model, args.yandex_voice, args.confirm_paid_cloud)):
        parser.error("Yandex requires explicit model, compatible voice and --confirm-paid-cloud")
    if args.dialogue == "aurora" and args.prompt_file:
        parser.error("--prompt-file cannot be combined with --dialogue aurora")
    if args.mode == "local" and not all((args.tone_dir, args.llm_model, args.tts_model)):
        parser.error("local mode requires all three installed models")
    try:
        budget_from_args(args)
    except ValueError as exc:
        parser.error(str(exc))
    observation = {} if args.record_dir else None
    try:
        asyncio.run(run(args, observation=observation))
    except (Exception, KeyboardInterrupt) as exc:
        print("Staging stopped:", failure_reason(exc), "; check durable state and SIP channel before retry")
        raise SystemExit(2) from None
    if observation is not None:
        print(json.dumps({
            "session_uuid": observation.get("session_uuid"),
            "recording_candidate": observation.get("recording_candidate"),
            "recording_error": observation.get("recording_error"),
            "provider_failure": observation.get("provider_failure"),
        }, ensure_ascii=False))


if __name__ == "__main__":
    main()
