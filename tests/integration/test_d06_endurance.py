"""Measured D06 endurance over the real D01 orchestration and one durable DB.

The host/telephony/provider emulators remain offline; no concurrent call
limit is raised. D06_ENDURANCE_SESSIONS selects 1..1000 admitted calls.
"""
import asyncio
import gc
import json
import os
import platform
import time
from pathlib import Path

import aiohttp
import pytest

from core import voice_accounting
from core.freeswitch_media import MediaBridge
from core.legacy_esl import LegacyESLClient
from core.latency_metrics import LatencySamples
from core.provider_state_store import ProviderStateStore
from core.voice_budget import VoiceBudget
from scripts import staging_smoke
from tests.integration.d01_harness import D01Stand
from tests.integration.test_d03_load import rss_bytes
from tests.integration.test_staging_smoke import environment  # noqa: F401


def _count_handles():
    if os.name == "posix" and Path("/proc/self/fd").is_dir():
        return len(list(Path("/proc/self/fd").iterdir())), "fd"
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        count = wintypes.DWORD()
        if kernel.GetProcessHandleCount(kernel.GetCurrentProcess(), ctypes.byref(count)):
            return count.value, "handle"
    return None, "unavailable"


def _percentiles(values):
    samples = LatencySamples(capacity=max(1, len(values)))
    for value in values:
        samples.add(value)
    return samples.summary()


def _write_report(report, name):
    root = os.getenv("D06_METRICS_DIR")
    if root:
        path = Path(root)
        path.mkdir(parents=True, exist_ok=True)
        target = path / (name + ".json")
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False),
                        encoding="utf-8")
        os.replace(temp, target)
    summary = {k: v for k, v in report.items() if k not in ("calls", "samples")}
    print("D06_METRICS " + json.dumps(summary, ensure_ascii=False, allow_nan=False))


class Probe:
    """Only retain resource references for one call, then assert and discard."""
    def __init__(self, monkeypatch):
        self.bridges, self.clients, self.http = [], [], []
        self.samples = []
        self.started = time.perf_counter()
        self.cpu_start = time.process_time()
        for cls, bucket in ((MediaBridge, self.bridges), (LegacyESLClient, self.clients),
                            (aiohttp.ClientSession, self.http)):
            original = cls.__init__
            def observe(obj, *args, _original=original, _bucket=bucket, **kwargs):
                _original(obj, *args, **kwargs)
                _bucket.append(obj)
            monkeypatch.setattr(cls, "__init__", observe)

    def sample(self, stand=None, *, phase="during", index=None):
        handles, kind = _count_handles()
        sample = {"elapsed_s": round(time.perf_counter() - self.started, 4),
                  "cpu_s": round(time.process_time() - self.cpu_start, 4),
                  "rss_bytes": rss_bytes(), "handles": handles, "handle_kind": kind,
                  "tasks": len(asyncio.all_tasks()), "phase": phase, "index": index,
                  "media_ws": sum(b._ws is not None and not b._ws.closed for b in self.bridges),
                  "http_sessions": sum(not h.closed for h in self.http),
                  "esl_connections": sum(c is not None and not c[1].is_closing()
                                         for client in self.clients
                                         for c in (client._command, client._events)),
                  "peer_connections": len(stand.peer.writers) if stand and stand.peer else 0}
        self.samples.append(sample)
        return sample

    async def watch(self, stand):
        while True:
            self.sample(stand)
            await asyncio.sleep(.1)

    async def assert_closed(self, stand, baseline):
        deadline = asyncio.get_running_loop().time() + 2
        while set(asyncio.all_tasks()) - baseline and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(.01)
        assert not (set(asyncio.all_tasks()) - baseline)
        assert stand._esl is None
        peer = stand.peer
        assert not peer.handlers and not peer.writers
        assert peer.peer_task is None or peer.peer_task.done()
        for b in self.bridges:
            assert b.closed.is_set()
            assert b._ws is None or b._ws.closed
            assert b._runner is None or not b._runner.sites
        for c in self.clients:
            assert c._closed
            assert c._event_task is None or c._event_task.done()
            assert all(x is None or x[1].is_closing() for x in (c._command, c._events))
        assert all(h.closed for h in self.http)
        self.bridges.clear()
        self.clients.clear()
        self.http.clear()


@pytest.mark.asyncio
async def test_d06_measured_endurance(tmp_path, monkeypatch, environment):
    sessions = int(os.getenv("D06_ENDURANCE_SESSIONS", "1"))
    assert 1 <= sessions <= 1000
    stand = D01Stand(tmp_path, monkeypatch, shared_sessions=sessions)
    probe = Probe(monkeypatch)
    raw_ttfa, calls, seen = [], [], set()
    observed = []
    original_report = staging_smoke.report

    def capture(*args, **kwargs):
        observed.extend(args[2].get("ttfa_samples_ms", []))
        return original_report(*args, **kwargs)

    monkeypatch.setattr(staging_smoke, "report", capture)
    report = {"schema": "d06-endurance-v1", "platform": platform.platform(),
              "python": platform.python_version(), "requested": sessions,
              "admission_limit": 1, "state": "shared_sqlite", "calls": calls,
              "samples": probe.samples, "ok": False}
    await stand.start()
    gc.collect()
    before = probe.sample(stand, phase="baseline")
    watch = asyncio.create_task(probe.watch(stand))
    baseline = set(asyncio.all_tasks())
    start = time.perf_counter()
    try:
        for index in range(sessions):
            await stand.begin()
            peer = stand.peer
            # Verify the durable slot at the actual switch ANSWER boundary.
            original_event = peer.event
            slots = []

            async def event(name, extra):
                if name == "CHANNEL_ANSWER":
                    with ProviderStateStore(stand.args.state).transaction() as state:
                        assert state.active is not None and state.active[0] == peer.uuid
                        slots.append(1)
                await original_event(name, extra)

            peer.event = event
            observed.clear()
            started = time.perf_counter()
            result = None
            try:
                result = await asyncio.wait_for(staging_smoke.run(stand.args), 25)
                assert peer.peer_task is not None
                await asyncio.wait_for(peer.peer_task, 5)
            finally:
                await stand.close_session()
                # Per-peer monkeypatch must not retain old peers over 1000 calls.
                peer.event = original_event
            elapsed = (time.perf_counter() - started) * 1000
            uid = peer.uuid
            originates = sum(c.startswith("originate ") for c in peer.commands)
            crm_writes = stand.crm_calls.count("crm.timeline.comment.add")
            calls.append({"index": index + 1, "uuid": uid, "elapsed_ms": round(elapsed, 3),
                          "ttfa_ms": list(observed), "originate": originates, "crm_writes": crm_writes,
                          "active_slots_observed": slots, "result": result["termination_cause"],
                          "crm": result["bitrix24_status"], "released": False, "resources_closed": False})
            assert uid not in seen and originates == crm_writes == 1
            seen.add(uid)
            assert slots == [1]
            assert result["termination_cause"] == "NORMAL_CLEARING"
            assert result["bitrix24_status"] == "confirmed" and result["recording_path"]
            assert result["turns"] >= 1 and observed
            raw_ttfa.extend(observed)
            store = ProviderStateStore(stand.args.state)
            with store.transaction() as state:
                assert state.active is None
            calls[-1]["released"] = True
            with VoiceBudget(stand.args.state)._transaction() as db:
                assert voice_accounting.status(db, uid)["terminal"] == 1
            await probe.assert_closed(stand, baseline)
            calls[-1]["resources_closed"] = True
            probe.sample(stand, phase="after_call", index=index + 1)
        with store._db() as db:
            terminal = db.execute("SELECT session_id FROM staging_budget_terminal").fetchall()
            ledger = db.execute("SELECT session_id FROM voice_budget_call").fetchall()
            confirmed = db.execute("SELECT session_uuid FROM staging_smoke_outbox WHERE status='confirmed'").fetchall()
            assert {row[0] for row in terminal} == {row[0] for row in ledger} == {row[0] for row in confirmed} == seen
            assert len(terminal) == len(ledger) == len(confirmed) == sessions
            receipts = db.execute("SELECT session_uuid,comment_id FROM staging_smoke_outbox").fetchall()
            assert len({receipt for _, receipt in receipts}) == sessions
            assert set(stand.comments) == {receipt for _, receipt in receipts}
            assert all(uid in stand.comments[receipt]["COMMENT"] for uid, receipt in receipts)
        report.update(ok=True, durable_terminal=len(terminal), durable_crm_confirmed=len(confirmed),
                      remote_crm_records=len(stand.comments))
    except BaseException as exc:
        report["error_type"] = type(exc).__name__
        raise
    finally:
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
        await stand.stop()
        gc.collect()
        after = probe.sample(stand, phase="final")
        elapsed = time.perf_counter() - start
        post = [s for s in probe.samples if s["phase"] == "after_call"]
        fields = ("rss_bytes", "handles", "tasks", "media_ws", "http_sessions",
                  "esl_connections", "peer_connections")
        peaks = {field: max((s[field] for s in probe.samples if s[field] is not None), default=None)
                 for field in fields}
        report.update(elapsed_s=round(elapsed, 3),
                      cpu_s=round(time.process_time() - probe.cpu_start, 3),
                      cpu_pct_one_core=round(100 * (time.process_time() - probe.cpu_start) /
                                             max(time.perf_counter() - probe.started, .001), 2),
                      baseline=before, final=after, peaks=peaks,
                      completed=len(calls), successful=sum(c["result"] == "NORMAL_CLEARING" and c["crm"] == "confirmed" for c in calls),
                      failed=sessions - sum(c["result"] == "NORMAL_CLEARING" and c["crm"] == "confirmed" for c in calls),
                      duplicate_originate=sum(max(0, c["originate"] - 1) for c in calls),
                      duplicate_crm=sum(max(0, c["crm_writes"] - 1) for c in calls),
                      duplicate_uuid=len(calls)-len(seen),
                      unresolved_slots=sum(not c["released"] for c in calls),
                      resource_cleanup_failures=sum(not c["resources_closed"] for c in calls),
                      call_latency=_percentiles([c["elapsed_ms"] for c in calls]),
                      ttfa=_percentiles(raw_ttfa),
                      rss_after_calls=[s["rss_bytes"] for s in post],
                      handles_after_calls=[s["handles"] for s in post])
        _write_report(report, "endurance-" + str(sessions))
