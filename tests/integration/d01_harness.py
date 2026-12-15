"""Reusable D01 stand: real SwitchPeer (ESL + PCM WebSocket), real local HTTP
provider/CRM boundary and staging_smoke.run. Only external peers and native
inference are emulated; the production smoke path is exercised end to end.
"""
import asyncio
import copy
import time
import functools
import json
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
from aiohttp import web
import numpy as np

from core import smoke_crm
from core.provider_state_store import ProviderStateStore
from middleware import bitrix
from scripts import staging_duplex_call, staging_smoke
from tests.integration.test_d01_smoke import NativeModel, SwitchPeer, register_tariff
from tests.integration.test_staging_smoke import arguments

CRM_PORTAL = "test.bitrix24.ru"
CRM_DEAL_ID = "71"
COMMENT_ID = "91"


class D01Stand:
    def __init__(self, tmp_path, monkeypatch, *, shared_sessions=None):
        self.tmp_path = Path(tmp_path)
        self.monkeypatch = monkeypatch
        self.peer = None
        self.args = None
        self.native = None
        self.provider_calls = []
        self.crm_calls = []
        self.comments = {}
        self._runner = None
        self._url = None
        self._esl = None
        self._session = 0
        self.shared_sessions = shared_sessions
        self._shared_args = None

    # -- setup ---------------------------------------------------------
    async def start(self):
        monkeypatch = self.monkeypatch
        pkg, pipeline = ModuleType("tone"), ModuleType("tone.pipeline")
        pipeline.StreamingCTCPipeline = SimpleNamespace(from_local=lambda _: self.native)
        monkeypatch.setitem(sys.modules, "tone", pkg)
        monkeypatch.setitem(sys.modules, "tone.pipeline", pipeline)
        from scripts import local_voice_preflight
        if self.shared_sessions is None:
            monkeypatch.setattr(local_voice_preflight, "preflight",
                                AsyncMock(return_value={"prerequisites_present": True}))
        else:
            # AsyncMock retains every call/await argument and traceback graph.
            # The endurance stub has identical behavior without a history.
            async def ready(_args):
                return {"prerequisites_present": True}
            monkeypatch.setattr(local_voice_preflight, "preflight", ready)
        if os.name != "posix":
            monkeypatch.setattr(staging_duplex_call, "require_private_directory",
                                lambda p, **_: Path(p))

            def prepare(p, uid):
                path = Path(p) / (uid + ".wav")
                with path.open("xb"):
                    pass
                return path

            monkeypatch.setattr(staging_duplex_call, "prepare_recording", prepare)
        app = web.Application()
        app.router.add_post("/api/chat", self._llm)
        app.router.add_post("/v1/audio/speech", self._tts)
        app.router.add_post("/rest/{method}", self._crm)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=2)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self._url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        from core import ollama_streaming, qwen_omni_tts
        monkeypatch.setattr(ollama_streaming, "OllamaStreamingLLM",
                            functools.partial(ollama_streaming.OllamaStreamingLLM,
                                              base_url=self._url))
        monkeypatch.setattr(qwen_omni_tts, "QwenOmniStreamingTTS",
                            functools.partial(qwen_omni_tts.QwenOmniStreamingTTS,
                                              base_url=self._url))
        monkeypatch.setattr(bitrix.b24_token_manager, "load_tokens",
                            lambda: SimpleNamespace(domain=self.args.crm_portal,
                                                    access_token="mock-access",
                                                    is_expired=False))
        post = aiohttp.ClientSession.post

        def local_post(session, target, *a, **kw):
            target = str(target)
            if target.startswith("https://" + CRM_PORTAL + "/rest/"):
                target = self._url + target.removeprefix("https://" + CRM_PORTAL)
            assert target.startswith(self._url + "/"), "unexpected external HTTP request"
            return post(session, target, *a, **kw)

        monkeypatch.setattr(aiohttp.ClientSession, "post", local_post)

    async def stop(self):
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def begin(self, case="success"):
        self._session += 1
        directory = self.tmp_path / f"session{self._session}"
        directory.mkdir(mode=0o700, exist_ok=True)
        if self.shared_sessions is None:
            self.args = arguments(directory)
            register_tariff(self.args)
        elif self._shared_args is None:
            from core.voice_budget import VoiceBudget
            from core.voice_cost import Rate
            from core import voice_accounting
            self.args = arguments(directory)
            with VoiceBudget(self.args.state)._transaction() as db:
                # The synthetic test budget intentionally covers every call
                # without inventing CDR evidence or releasing unknown charges.
                db.execute("UPDATE voice_budget_period SET limit_micro=? WHERE period='test'",
                           (self.shared_sessions * 5000000,))
                now = int(time.time())
                voice_accounting.register(db, "test", now-60, now+86400,
                                          {"telephony": Rate("ms", 1000, "0.01", False)})
            self._shared_args = copy.copy(self.args)
        else:
            self.args = copy.copy(self._shared_args)
            records = directory / "records"
            records.mkdir(mode=0o700)
            self.args.record_dir = records
        if self.shared_sessions is not None:
            self.args.session_artifact = str(directory / "correlation.json")
        self.args.confirm_test_crm = True
        self.args.crm_portal = CRM_PORTAL
        self.args.crm_deal_id = CRM_DEAL_ID
        if self.shared_sessions is None or self._session == 1:
            self.monkeypatch.setenv("STAGING_SMOKE_CRM_PORTAL", self.args.crm_portal)
            self.monkeypatch.setenv("STAGING_SMOKE_CRM_DEAL_ID", self.args.crm_deal_id)
        self.provider_calls = []
        self.crm_calls = []
        if self.shared_sessions is None:
            self.comments = {}
        self.native = NativeModel()
        self.peer = SwitchPeer(directory, reject_originate=case == "originate_rejected")
        self._esl = await asyncio.start_server(self.peer.handle, "127.0.0.1", 0)
        self.args.esl_port = self._esl.sockets[0].getsockname()[1]

    async def close_session(self):
        if self._esl is not None:
            self._esl.close()
            await self._esl.wait_closed()
            self._esl = None
        if self.peer is not None:
            await self.peer.close()

    async def run(self, case="success", timeout=15):
        await self.begin(case)
        try:
            result = await asyncio.wait_for(staging_smoke.run(self.args), timeout)
            if self.peer.peer_task is not None:
                await asyncio.wait_for(self.peer.peer_task, 5)
            return result
        finally:
            await self.close_session()

    # -- emulated external peers ---------------------------------------
    async def _llm(self, request):
        data = await request.json()
        self.provider_calls.append(("llm", data["messages"][-1]["content"]))
        events = [{"message": {"content": "Ответ."}, "done": False},
                  {"message": {"content": ""}, "done": True}]
        return web.Response(body=b"".join(json.dumps(e).encode() + b"\n" for e in events),
                            content_type="application/x-ndjson")

    async def _tts(self, request):
        data = await request.json()
        self.provider_calls.append(("tts", data["input"]))
        amplitude = 10000 if any(kind == "llm" for kind, _ in self.provider_calls) else 1000
        return web.Response(body=np.full(480, amplitude, dtype="<i2").tobytes(),
                            content_type="audio/pcm")

    async def _crm(self, request):
        method = request.match_info["method"]
        data = await request.json()
        assert data.pop("auth") == "mock-access"
        self.crm_calls.append(method)
        if method == "crm.deal.get":
            assert data["id"] == CRM_DEAL_ID
            result = {"ID": CRM_DEAL_ID, "CLOSED": "N", "TITLE": "[DIALER TEST] Smoke"}
        elif method == "crm.deal.contact.items.get":
            assert data["id"] == CRM_DEAL_ID
            result = [{"CONTACT_ID": "81"}]
        elif method == "crm.contact.get":
            assert data["id"] == "81"
            result = {"ID": "81", "PHONE": [{"VALUE": self.args.call}]}
        elif method == "crm.timeline.comment.add":
            assert smoke_crm.state(ProviderStateStore(self.args.state), self.peer.uuid) == "sending"
            assert data["fields"]["ENTITY_ID"] == CRM_DEAL_ID
            assert self.args.call not in data["fields"]["COMMENT"]
            receipt = COMMENT_ID if self.shared_sessions is None else str(91 + len(self.comments))
            self.comments[receipt] = {**data["fields"], "ID": receipt}
            result = receipt
        elif method == "crm.timeline.comment.get":
            result = dict(self.comments[data["id"]])
        else:
            raise AssertionError(method)
        return web.json_response({"result": result})
