"""B07: exercise actual adapters and staging admission with offline boundaries."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
from aiohttp import web
import pytest

from core.provider_contract import ProviderFailure, validate_profile, failure_reason
from core.ollama_streaming import OllamaStreamingLLM
from core.qwen_omni_tts import QwenOmniStreamingTTS
from core.yandex_duplex import YandexDuplex
from core.provider_selector import ProviderSelector, VoiceProfile, Readiness
from core.provider_state_store import ProviderStateStore
from core.do_not_call import add_number
from core.voice_budget import VoiceBudget, BudgetExceeded
from scripts import staging_duplex_call as stage


@asynccontextmanager
async def server(handler):
    app = web.Application()
    app.router.add_post("/api/chat", handler)
    app.router.add_post("/v1/audio/speech", handler)
    runner = web.AppRunner(app, shutdown_timeout=.2)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    finally:
        await runner.cleanup()


async def collect(adapter, kind):
    async def phrase():
        yield "Test."
    stream = adapter.generate("Test") if kind == "ollama" else adapter.synthesize(phrase())
    return [item async for item in stream]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ollama", "qwen"])
@pytest.mark.parametrize("status,reason", [(401,"authentication"),(403,"authentication"),
    (429,"quota_exhausted"),(503,"provider_unavailable")])
async def test_http_failure_no_retry(kind, status, reason):
    calls = []
    async def handler(request):
        calls.append(await request.json())
        return web.Response(status=status)
    async with server(handler) as url:
        adapter = (OllamaStreamingLLM("model","prompt",base_url=url) if kind=="ollama"
                   else QwenOmniStreamingTTS("model","voice",base_url=url))
        with pytest.raises(ProviderFailure) as caught:
            await collect(adapter,kind)
        assert caught.value.reason == reason
        assert caught.value.status == status
        assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["ollama","qwen"])
async def test_timeout_no_retry(kind):
    calls = []
    release = asyncio.Event()
    async def handler(request):
        calls.append(await request.json())
        await release.wait()
        return web.Response()
    async with server(handler) as url:
        adapter = (OllamaStreamingLLM("model","prompt",base_url=url,timeout_s=.25) if kind=="ollama"
                   else QwenOmniStreamingTTS("model","voice",base_url=url,timeout_s=.25))
        try:
            with pytest.raises(ProviderFailure) as caught:
                await collect(adapter,kind)
            assert caught.value.reason == "provider_timeout"
            assert len(calls)==1
        finally:
            release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("mime,raw", [("audio/l16",b"ab"),("audio/pcm",b"a"),("audio/wav",b"ab")])
async def test_bad_tts_format(mime,raw):
    async def handler(request):
        return web.Response(body=raw,content_type=mime)
    async with server(handler) as url:
        with pytest.raises(ValueError):
            await collect(QwenOmniStreamingTTS("model","voice",base_url=url),"qwen")


@pytest.mark.asyncio
@pytest.mark.parametrize("message,reason", [
    (SimpleNamespace(type=aiohttp.WSMsgType.CLOSED),"provider_transport_lost"),
    (SimpleNamespace(type=aiohttp.WSMsgType.TEXT,data='{"type":"error","error":{"code":"insufficient_quota"}}'),"quota_exhausted"),
    (SimpleNamespace(type=aiohttp.WSMsgType.TEXT,data='{"type":"error","error":{"code":"invalid_api_key"}}'),"authentication")])
async def test_ws_errors(message,reason):
    ws=SimpleNamespace(receive=AsyncMock(return_value=message))
    with pytest.raises(ProviderFailure) as caught:
        await YandexDuplex.event(ws)
    assert caught.value.reason == reason
    ws.receive.assert_awaited_once()


@pytest.mark.parametrize("change", [{"streaming":False},{"cancellation":False},{"max_session_s":179},{"output_pcm":None}])
def test_incompatible_capabilities(change):
    y=YandexDuplex("folder","offline-key","model","voice")
    y.capabilities=replace(y.capabilities,**change)
    with pytest.raises(ValueError):
        validate_profile("yandex",(y,))


def test_missing_key():
    with pytest.raises(ProviderFailure) as caught:
        YandexDuplex("folder","","model","voice")
    assert caught.value.reason=="missing_key"


@pytest.mark.parametrize("reason", ["quota_exhausted","authentication","missing_key"])
def test_selector_explicit_refusal_does_not_fallback(reason):
    profiles=[VoiceProfile("primary","v1",True),VoiceProfile("backup","v1",True)]
    selector=ProviderSelector(profiles,clock=lambda:100)
    ready=[Readiness(p.profile_id,p.revision,99,True,True,True,True,True) for p in profiles]
    ready[0]=replace(ready[0],failure_reason=reason)
    with pytest.raises(ProviderFailure) as caught:
        selector.reserve("one",ready)
    assert caught.value.reason==reason
    assert selector.reserve("two",[ready[1]]).profile_id=="backup"
    with pytest.raises(RuntimeError):
        selector.reserve("three",[ready[1]])


def args(tmp_path,monkeypatch,limit=10000000):
    path=tmp_path/"state.sqlite"
    ProviderStateStore(path).initialize()
    VoiceBudget(path).configure_period("test",limit)
    for name in ("ESL_HOST","ESL_PORT","CALLER_ID","SIP_GATEWAY"):
        monkeypatch.delenv(name,raising=False)
    monkeypatch.setenv("ESL_PASSWORD","offline-secret")
    monkeypatch.setenv("YC_REALTIME_FOLDER_ID","folder")
    monkeypatch.setenv("YC_REALTIME_API_KEY","offline-key")
    return SimpleNamespace(state=str(path),call="79000000001",caller_id="79000000002",
        gateway="test_gateway",esl_port=8021,mode="yandex",confirm_paid_cloud=True,
        yandex_model="model",yandex_voice="voice",catalog=False,scenario="free",queue_job=None,
        budget_period="test",tariff_revision="test",reserve_rub="5")


@pytest.mark.asyncio
async def test_real_entry_missing_key_never_connects(tmp_path,monkeypatch):
    cfg=args(tmp_path,monkeypatch)
    monkeypatch.delenv("YC_REALTIME_API_KEY")
    esl=MagicMock()
    monkeypatch.setattr(stage,"LegacyESLClient",esl)
    with pytest.raises(ProviderFailure) as caught:
        await stage.run(cfg)
    assert caught.value.reason=="missing_key"
    esl.assert_not_called()


@pytest.mark.asyncio
async def test_suppressed_number_is_blocked_before_esl_or_cloud(tmp_path,monkeypatch):
    cfg = args(tmp_path, monkeypatch)
    suppression = Path(cfg.state).with_suffix(".do-not-call.json")
    add_number(suppression, cfg.call)
    esl = MagicMock()
    monkeypatch.setattr(stage, "LegacyESLClient", esl)
    with pytest.raises(RuntimeError, match="do-not-call"):
        await stage.run(cfg)
    esl.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["quota_exhausted","authentication","provider_timeout","provider_transport_lost"])
async def test_paid_setup_failure_keeps_reservation_no_originate(tmp_path,monkeypatch,reason):
    cfg=args(tmp_path,monkeypatch)
    esl=SimpleNamespace(connect=AsyncMock(),api=AsyncMock(return_value="true"),
                        subscribe_events=AsyncMock(),close=MagicMock())
    monkeypatch.setattr(stage,"LegacyESLClient",lambda *a,**k:esl)
    attempts=[]
    @asynccontextmanager
    async def connect(self):
        attempts.append(self)
        raise ProviderFailure("yandex",reason)
        yield
    monkeypatch.setattr(YandexDuplex,"connect",connect)
    with pytest.raises(ProviderFailure) as caught:
        await stage.run(cfg)
    assert caught.value.reason==reason
    assert len(attempts)==1
    esl.api.assert_awaited_once_with("module_exists mod_audio_stream")
    with ProviderStateStore(cfg.state).transaction() as state:
        assert state.active[1]=="duplex_yandex"
    assert VoiceBudget(cfg.state).summary("test")["reserved_micro"]==5000000
    with pytest.raises(RuntimeError,match="unreconciled"):
        await stage.run(cfg)
    assert len(attempts)==1


@pytest.mark.asyncio
async def test_budget_exhausted_before_paid_setup(tmp_path,monkeypatch):
    cfg=args(tmp_path,monkeypatch,limit=1)
    esl=SimpleNamespace(connect=AsyncMock(),api=AsyncMock(return_value="true"),
                        subscribe_events=AsyncMock(),close=MagicMock())
    monkeypatch.setattr(stage,"LegacyESLClient",lambda *a,**k:esl)
    connect=MagicMock()
    monkeypatch.setattr(YandexDuplex,"connect",connect)
    with pytest.raises(BudgetExceeded) as caught:
        await stage.run(cfg)
    assert failure_reason(caught.value)=="quota_exhausted"
    connect.assert_not_called()
    esl.api.assert_awaited_once_with("module_exists mod_audio_stream")
    with ProviderStateStore(cfg.state).transaction() as state:
        assert state.active is None
