"""D01: real smoke orchestration, TCP ESL, WS PCM, local HTTP and SQLite.
Only external peers/native inference and Windows filesystem permissions are
emulated. No actual telephone, vendor API, model or account is used.
"""
import asyncio
import functools
import json
import os
import re
import sys
import time
import wave
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
from aiohttp import web
import numpy as np
import pytest
from core import smoke_crm, voice_accounting
from core.esl_client import PersistentFifoWriter
from core.voice_budget import VoiceBudget
from core.voice_cost import Rate
from core.provider_state_store import ProviderStateStore
from middleware import bitrix
from scripts import staging_smoke, staging_duplex_call, staging_smoke_review
from tests.integration.test_staging_smoke import arguments, environment


class NativeModel:
    CHUNK_SIZE = 2400

    def __init__(self):
        self.finalized = 0

    def forward(self, samples, state):
        assert samples.dtype == np.int32 and len(samples) == 2400
        return [], (state or 0) + 1

    def finalize(self, state):
        self.finalized += 1
        return [SimpleNamespace(text="Тест")], state


class SwitchPeer:
    """Actual ESL protocol peer plus remote side of the PCM WebSocket."""
    def __init__(self, directory, *, reject_originate=False):
        self.directory = directory
        self.reject_originate = reject_originate
        self.started = None
        self.writers = set()
        self.handlers = set()
        self.commands = []
        self.peer_task = None
        self.event_writer = None
        self.uuid = None
        self.recording = None
        self.token = None
        self.played = bytearray()
        self.fifo_played = bytearray()

    async def send(self, writer, header, body=""):
        raw = body.encode()
        writer.write(header.encode() + (f"\nContent-Length: {len(raw)}".encode() if raw else b"") + b"\n\n" + raw)
        await writer.drain()

    async def event(self, name, extra):
        await self.send(self.event_writer, "Content-Type: text/event-plain",
                        f"Event-Name: {name}\nUnique-ID: {self.uuid}\n{extra}\n")

    def finalize_recording(self):
        assert self.recording is not None
        with wave.open(str(self.recording), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(8000)
            length = max(2, 2 * round((asyncio.get_running_loop().time() - self.started) * 8000))
            w.writeframes(bytes(self.played[:length]).ljust(length, b"\x00"))

    async def media(self, url):
        reader = None
        fifo = None
        if os.name == "posix":
            path = self.directory / "playback.fifo"
            os.mkfifo(path, 0o600)
            reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            fifo = PersistentFifoWriter(str(path))

        async def receive(ws):
            item = await ws.receive(timeout=4)
            assert item.type == aiohttp.WSMsgType.BINARY and 0 < len(item.data) <= 320
            self.played.extend(item.data)
            if fifo:
                await fifo.write(item.data)
                self.fifo_played.extend(os.read(reader, 4096))
            return np.max(np.abs(np.frombuffer(item.data, dtype="<i2").astype(np.int32)))

        try:
            async with aiohttp.ClientSession() as http, http.ws_connect(
                    url, headers={"Authorization": self.token}) as ws:
                assert await receive(ws) < 5000  # actual greeting PCM
                await asyncio.sleep(.2)
                for frame in [np.full(160, 4000, dtype="<i2").tobytes()]*6 + [bytes(320)]*30:
                    await ws.send_bytes(frame)
                    await asyncio.sleep(.01)
                async with asyncio.timeout(5):
                    # TTS response PCM has a different amplitude from the greeting.
                    while await receive(ws) < 5000:
                        pass
                await asyncio.sleep(.15)
                self.finalize_recording()
                await self.event("CHANNEL_HANGUP", "Hangup-Cause: NORMAL_CLEARING")
                await asyncio.sleep(.1)
        finally:
            if fifo:
                await fifo.close()
            if reader is not None:
                os.close(reader)

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.handlers.add(task)
        self.writers.add(writer)
        try:
            await self.send(writer, "Content-Type: auth/request")
            assert await reader.readuntil(b"\n\n") == b"auth offline-secret\n\n"
            await self.send(writer, "Content-Type: command/reply\nReply-Text: +OK accepted")
            while True:
                raw = (await reader.readuntil(b"\n\n")).decode().strip()
                if raw.startswith("event plain "):
                    self.event_writer = writer
                    await self.send(writer, "Content-Type: command/reply\nReply-Text: +OK")
                    continue
                assert raw.startswith("api ")
                command = raw[4:]
                self.commands.append(command)
                response = "+OK"
                if command.startswith("module_exists "):
                    response = "true"
                elif command.startswith("originate "):
                    self.uuid = re.search(r"origination_uuid=([0-9a-f-]+)", command)[1]
                    response = "-ERR CALL_REJECTED" if self.reject_originate else "+OK " + self.uuid
                elif " STREAM_EXTRA_HEADERS " in command:
                    self.token = json.loads(command.split(" STREAM_EXTRA_HEADERS ", 1)[1])["Authorization"]
                elif command.startswith("uuid_record ") and " start " in command:
                    self.recording = Path(command.split(" start ", 1)[1])
                    assert self.recording.is_file() and self.recording.stat().st_size == 0
                elif command.startswith("uuid_audio_stream ") and " start ws://" in command:
                    self.peer_task = asyncio.create_task(self.media(command.split()[3]))
                elif command.startswith("uuid_record ") and " stop " in command:
                    self.finalize_recording()
                await self.send(writer, "Content-Type: api/response", response)
                if command.startswith("originate ") and not self.reject_originate:
                    self.started = asyncio.get_running_loop().time()
                    await self.event("CHANNEL_ANSWER", "Call-Direction: outbound\nvariable_AI_Call: 1")
                elif command.startswith("uuid_kill "):
                    await self.event("CHANNEL_HANGUP", "Hangup-Cause: NORMAL_CLEARING")
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionResetError:
                # A killed remote process can reset a Windows TCP socket.
                # The transport must already be closing; still unregister it.
                assert writer.is_closing()
            finally:
                self.writers.discard(writer)
                self.handlers.discard(task)

    async def close(self):
        if self.peer_task and not self.peer_task.done():
            self.peer_task.cancel()
        if self.peer_task:
            await asyncio.gather(self.peer_task, return_exceptions=True)
        for writer in tuple(self.writers):
            writer.close()
        await asyncio.gather(*tuple(self.handlers), return_exceptions=True)


def register_tariff(args):
    with VoiceBudget(args.state)._transaction() as db:
        now = int(time.time())
        voice_accounting.register(db, "test", now-60, now+600,
                                  {"telephony": Rate("ms", 1000, "0.01", False)})


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["success", "wrong_receipt", "ordinary_deal", "originate_rejected"])
async def test_real_smoke_boundaries(tmp_path, monkeypatch, environment, case):
    bad_receipt = case == "wrong_receipt"
    args = arguments(tmp_path)
    register_tariff(args)
    args.confirm_test_crm = True
    args.crm_portal = "test.bitrix24.ru"
    args.crm_deal_id = "71"
    monkeypatch.setenv("STAGING_SMOKE_CRM_PORTAL", args.crm_portal)
    monkeypatch.setenv("STAGING_SMOKE_CRM_DEAL_ID", args.crm_deal_id)
    provider_calls, crm_calls = [], []
    comments = {}
    native = NativeModel()
    pkg, pipeline = ModuleType("tone"), ModuleType("tone.pipeline")
    pipeline.StreamingCTCPipeline = SimpleNamespace(from_local=lambda _: native)
    monkeypatch.setitem(sys.modules, "tone", pkg)
    monkeypatch.setitem(sys.modules, "tone.pipeline", pipeline)
    from scripts import local_voice_preflight
    monkeypatch.setattr(local_voice_preflight, "preflight", AsyncMock(return_value={"prerequisites_present": True}))
    # Windows tests exercise real file bytes, not a claim about POSIX permissions.
    if os.name != "posix":
        monkeypatch.setattr(staging_duplex_call, "require_private_directory", lambda p, **_: Path(p))
        def prepare(p, uid):
            path = Path(p)/(uid+".wav")
            with path.open("xb"):
                pass
            return path
        monkeypatch.setattr(staging_duplex_call, "prepare_recording", prepare)
    peer = SwitchPeer(tmp_path, reject_originate=case == "originate_rejected")

    async def llm(request):
        data = await request.json()
        provider_calls.append(("llm", data["messages"][-1]["content"]))
        events = [{"message": {"content": "Ответ."}, "done": False}, {"message": {"content": ""}, "done": True}]
        return web.Response(body=b"".join(json.dumps(e).encode()+b"\n" for e in events), content_type="application/x-ndjson")

    async def tts(request):
        data = await request.json()
        provider_calls.append(("tts", data["input"]))
        amplitude = 10000 if any(kind == "llm" for kind, _ in provider_calls) else 1000
        return web.Response(body=np.full(480, amplitude, dtype="<i2").tobytes(), content_type="audio/pcm")

    async def crm(request):
        method = request.match_info["method"]
        data = await request.json()
        assert data.pop("auth") == "mock-access"
        crm_calls.append(method)
        if method == "crm.deal.get":
            assert data["id"] == "71"
            result = {"ID": "71", "CLOSED": "N", "TITLE": "Ordinary deal" if case == "ordinary_deal" else "[DIALER TEST] Smoke"}
        elif method == "crm.deal.contact.items.get":
            assert data["id"] == "71"
            result = [{"CONTACT_ID": "81"}]
        elif method == "crm.contact.get":
            assert data["id"] == "81"
            result = {"ID": "81", "PHONE": [{"VALUE": args.call}]}
        elif method == "crm.timeline.comment.add":
            assert smoke_crm.state(ProviderStateStore(args.state), peer.uuid) == "sending"
            assert data["fields"]["ENTITY_ID"] == "71"
            assert args.call not in data["fields"]["COMMENT"]
            comments["91"] = {**data["fields"], "ID": "91"}
            result = "91"
        elif method == "crm.timeline.comment.get":
            result = dict(comments[data["id"]])
            if bad_receipt:
                result["ENTITY_ID"] = "999"
        else:
            raise AssertionError(method)
        return web.json_response({"result": result})

    app = web.Application()
    app.router.add_post("/api/chat", llm)
    app.router.add_post("/v1/audio/speech", tts)
    app.router.add_post("/rest/{method}", crm)
    runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    from core import ollama_streaming, qwen_omni_tts
    monkeypatch.setattr(ollama_streaming, "OllamaStreamingLLM", functools.partial(ollama_streaming.OllamaStreamingLLM, base_url=url))
    monkeypatch.setattr(qwen_omni_tts, "QwenOmniStreamingTTS", functools.partial(qwen_omni_tts.QwenOmniStreamingTTS, base_url=url))
    monkeypatch.setattr(bitrix.b24_token_manager, "load_tokens", lambda: SimpleNamespace(domain=args.crm_portal, access_token="mock-access", is_expired=False))
    # Redirect only the approved synthetic HTTPS origin at the HTTP transport
    # boundary. Bitrix24Client.staging_call and response validation remain real.
    post = aiohttp.ClientSession.post
    def local_post(self, target, *a, **kw):
        target = str(target)
        if target.startswith("https://test.bitrix24.ru/rest/"):
            target = url + target.removeprefix("https://test.bitrix24.ru")
        assert target.startswith(url+"/"), "unexpected external HTTP request"
        return post(self, target, *a, **kw)
    monkeypatch.setattr(aiohttp.ClientSession, "post", local_post)
    server = await asyncio.start_server(peer.handle, "127.0.0.1", 0)
    args.esl_port = server.sockets[0].getsockname()[1]
    try:
        if case != "success":
            with pytest.raises(staging_smoke.SmokeFailure) as err:
                await asyncio.wait_for(staging_smoke.run(args), 15)
            result = err.value.result
            assert result["bitrix24_status"] == "unconfirmed"
            assert smoke_crm.state(ProviderStateStore(args.state), peer.uuid) == (
                "sending" if bad_receipt else None)
        else:
            result = await asyncio.wait_for(staging_smoke.run(args), 15)
            assert result["bitrix24_status"] == "confirmed"
        assert len(result) == 9
        if case == "originate_rejected":
            assert result["termination_cause"] == "unconfirmed"
            assert result["duration_s"] is None and result["recording_path"] is None
            assert result["cost_per_minute_rub"] is None
            assert not provider_calls and not crm_calls and peer.peer_task is None
            assert json.loads((tmp_path/("smoke-"+peer.uuid+".json")).read_text()) == {"session_uuid":peer.uuid}
            with ProviderStateStore(args.state).transaction() as st:
                assert st.active[0] == peer.uuid
            assert VoiceBudget(args.state).summary("test")["reserved_micro"] == 5000000
            return
        await asyncio.wait_for(peer.peer_task, 3)
        assert len(result) == 9 and result["termination_cause"] == "NORMAL_CLEARING"
        assert result["recording_path"] == str(peer.recording)
        assert result["cost_per_minute_rub"] is None
        assert result["turns"] >= 1 and native.finalized >= 1
        assert result["ttfa_p50_ms"] is not None
        assert len(peer.played) >= 640
        if os.name == "posix":
            assert peer.fifo_played == peer.played
        assert len([c for c in peer.commands if c.startswith("originate ")]) == 1
        artifact = tmp_path/("smoke-"+peer.uuid+".json")
        assert json.loads(artifact.read_text()) == {"session_uuid": peer.uuid}
        assert args.call not in json.dumps(result)
        assert crm_calls.count("crm.timeline.comment.add") == (0 if case == "ordinary_deal" else 1)
        store = ProviderStateStore(args.state)
        with store.transaction() as st:
            assert st.active is None
        with VoiceBudget(args.state)._transaction() as db:
            row = voice_accounting.status(db, peer.uuid)
            assert row["terminal"] == 1 and row["confirmed_micro"] is None
            assert {op["kind"] for op in json.loads(row["observed_json"])["operations"]} >= {"tone_stt", "ollama_llm", "qwen_tts"}
            voice_accounting.reconcile(db, peer.uuid, 4000, [{"meter":"telephony","unit":"ms","count":4000,
                "charged_micro":2000000,"source_id":"offline-cdr-1"}], "synthetic CDR and charges")
        assert staging_smoke.report(args.state, peer.uuid, {})["cost_per_minute_rub"] == 30
        report_file = tmp_path / "smoke.json"
        from core.private_storage import write_json
        write_json(report_file, result)
        review = staging_smoke_review.parser().parse_args(["--state", args.state,
            "--session-artifact", str(artifact), "--report-file", str(report_file)])
        refreshed = await staging_smoke_review.run(review)
        assert refreshed == {**result, "cost_per_minute_rub": 30}
        assert json.loads(report_file.read_text(encoding="utf-8")) == result
        if case == "ordinary_deal":
            assert crm_calls == ["crm.deal.get"]
            assert smoke_crm.state(store,peer.uuid) is None
        else:
            with pytest.raises(RuntimeError, match="already claimed"):
                await smoke_crm.deliver(store, bitrix.Bitrix24Client(), peer.uuid, args, os.environ)
            if bad_receipt:
                bad_receipt = False
                with pytest.raises(RuntimeError, match="receipt mismatch"):
                    await smoke_crm.reconcile(store, bitrix.Bitrix24Client(), peer.uuid, args, os.environ, "92")
                review.crm_portal, review.crm_deal_id = args.crm_portal, args.crm_deal_id
                review.confirm_test_crm, review.crm_comment_id = True, "91"
                refreshed = await staging_smoke_review.run(review)
                assert refreshed["bitrix24_status"] == "confirmed"
                assert refreshed["cost_per_minute_rub"] == 30
                assert smoke_crm.state(store, peer.uuid) == "confirmed"
            assert crm_calls.count("crm.timeline.comment.add") == 1
    finally:
        server.close()
        await server.wait_closed()
        await peer.close()
        await runner.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("confirm_test_crm", False), ("crm_deal_id", "999"), ("crm_portal", "other.bitrix24.ru")])
async def test_crm_allowlist_rejected_before_originate(tmp_path, monkeypatch, environment, field, value):
    args = arguments(tmp_path)
    args.crm_portal, args.crm_deal_id, args.confirm_test_crm = "test.bitrix24.ru", "71", True
    monkeypatch.setenv("STAGING_SMOKE_CRM_PORTAL", args.crm_portal)
    monkeypatch.setenv("STAGING_SMOKE_CRM_DEAL_ID", args.crm_deal_id)
    setattr(args, field, value)
    call = AsyncMock()
    monkeypatch.setattr(staging_smoke, "run_duplex", call)
    with pytest.raises(ValueError):
        await staging_smoke.run(args)
    call.assert_not_awaited()


def test_cli_invalid_arguments_emit_nine_fields(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["staging_smoke"])
    with pytest.raises(SystemExit) as exc:
        staging_smoke.main()
    assert exc.value.code == 2
    result = json.loads(capsys.readouterr().out)
    assert len(result) == 9 and result["termination_cause"] == "unconfirmed"
    assert result["cost_per_minute_rub"] is None
