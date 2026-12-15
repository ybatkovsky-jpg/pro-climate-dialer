"""Measured D06 endurance over the real D01 orchestration and one durable DB.

The host/telephony/provider emulators remain offline; no concurrent call
limit is raised. D06_ENDURANCE_SESSIONS selects 1..1000 admitted calls.
"""
import asyncio
import gc
import sqlite3
import sys
import threading
import weakref
from collections import Counter, defaultdict
from functools import lru_cache, wraps
from contextlib import contextmanager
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
from tests.integration.test_d03_load import process_memory
from tests.integration.test_staging_smoke import environment  # noqa: F401


@lru_cache(maxsize=1)
def _handle_api():
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    fn = kernel.GetProcessHandleCount
    fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    fn.restype = wintypes.BOOL
    return fn, kernel.GetCurrentProcess()


def _count_handles():
    if os.name == "posix" and Path("/proc/self/fd").is_dir():
        return len(list(Path("/proc/self/fd").iterdir())), "fd"
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        fn, handle = _handle_api()
        count = wintypes.DWORD()
        if fn(handle, ctypes.byref(count)):
            return count.value, "handle"
    return None, "unavailable"


@lru_cache(maxsize=1)
def _handle_types_api():
    """Windows process handle snapshot; no duplicated handles, no object names."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("HandleValue", wintypes.HANDLE), ("HandleCount", ctypes.c_size_t),
                    ("PointerCount", ctypes.c_size_t), ("GrantedAccess", wintypes.ULONG),
                    ("ObjectTypeIndex", wintypes.ULONG), ("HandleAttributes", wintypes.ULONG),
                    ("Reserved", wintypes.ULONG)]

    ntdll = ctypes.WinDLL("ntdll")
    fn = ntdll.NtQueryInformationProcess
    fn.argtypes = [wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p,
                   wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
    fn.restype = ctypes.c_long
    query_type = ntdll.NtQueryObject
    query_type.argtypes = [wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p,
                           wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
    query_type.restype = ctypes.c_long

    class UnicodeString(ctypes.Structure):
        _fields_ = [("Length", wintypes.USHORT), ("MaximumLength", wintypes.USHORT),
                    ("Buffer", ctypes.c_void_p)]

    return fn, Entry, query_type, UnicodeString


def _handle_types():
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    try:
        fn, entry, query_type, unicode_string = _handle_types_api()
        _, handle = _handle_api()
        # ProcessHandleInformation=51; optional diagnostic, not an OS gate.
        size = 65536
        for _ in range(5):
            buf = ctypes.create_string_buffer(size)
            used = wintypes.ULONG()
            status = fn(handle, 51, buf, size, ctypes.byref(used))
            if status == 0:
                header = 2 * ctypes.sizeof(ctypes.c_size_t)
                count = ctypes.c_size_t.from_buffer(buf).value
                if header + count * ctypes.sizeof(entry) > size:
                    return None
                entries = (entry * count).from_buffer(buf, header)
                counts = Counter()
                labels = {}
                for row in entries:
                    index = str(row.ObjectTypeIndex)
                    counts[index] += 1
                    if index in labels:
                        continue
                    # ObjectTypeInformation (2), NOT ObjectNameInformation.
                    # Query a handle already owned by this process, without
                    # duplication. A racing close merely leaves type unknown.
                    type_buffer = ctypes.create_string_buffer(4096)
                    length = wintypes.ULONG()
                    if query_type(row.HandleValue, 2, type_buffer, len(type_buffer),
                                  ctypes.byref(length)) == 0:
                        info = unicode_string.from_buffer(type_buffer)
                        base = ctypes.addressof(type_buffer)
                        if (info.Buffer and 0 < info.Length <= 256 and info.Length % 2 == 0
                                and base <= info.Buffer <= base+len(type_buffer)-info.Length):
                            labels[index] = ctypes.wstring_at(info.Buffer, info.Length//2)
                return {"counts_by_index": dict(counts), "type_names": labels}
            size = max(size * 2, used.value)
            if size > 16 * 1024 * 1024:
                break
    except (OSError, ValueError, AttributeError):
        pass
    return None


class History:
    """Raw records go to disk in stream mode; memory mode is the A/B control.

    Calls may be edited until the next append. Only the current row is kept
    in stream mode; materialization occurs AFTER the final memory sample.
    """
    def __init__(self, path=None):
        self.items = [] if path is None else None
        self.path = path
        self.pending = None
        self.count = 0
        self.file = path.open("w", encoding="utf-8") if path else None

    def append(self, item):
        if self.items is not None:
            self.items.append(item)
        else:
            self.flush_pending()
            self.pending = item
        self.count += 1

    def flush_pending(self):
        if self.pending is not None:
            self.file.write(json.dumps(self.pending, allow_nan=False) + "\n")
            self.pending = None

    def __len__(self):
        return self.count

    def __getitem__(self, index):
        if self.items is not None:
            return self.items[index]
        if index != -1 or self.pending is None:
            raise IndexError(index)
        return self.pending

    def finish(self):
        if self.items is not None:
            return self.items
        self.flush_pending()
        self.file.close()
        with self.path.open(encoding="utf-8") as source:
            return [json.loads(line) for line in source]


def _deep_bytes(value, visited=None):
    """Python-owned size, deliberately not an RSS estimator or native size."""
    if visited is None:
        visited = set()
    if id(value) in visited:
        return 0
    visited.add(id(value))
    size = sys.getsizeof(value)
    if isinstance(value, dict):
        size += sum(_deep_bytes(k, visited) + _deep_bytes(v, visited) for k,v in value.items())
    elif isinstance(value, (list, tuple, set)):
        size += sum(_deep_bytes(v, visited) for v in value)
    return size


class PhaseProfile:
    """Per-call elapsed time by actual operation, including worker-thread DB calls."""
    def __init__(self, mp):
        self.values = defaultdict(lambda: [0, 0.0, 0.0])
        self.lock = threading.Lock()
        self.enabled = os.getenv("D06_PROFILE", "0") == "1"
        if not self.enabled:
            return
        from core import smoke_crm
        for owner, name, key in ((smoke_crm, "deliver", "crm"),
                                  (staging_smoke, "run_duplex", "duplex"),
                                  (D01Stand, "begin", "stand_begin"),
                                  (D01Stand, "close_session", "stand_close")):
            original = getattr(owner, name)
            def wrap_async(fn, label):
                @wraps(fn)
                async def wrapped(*args, **kwargs):
                    t = time.perf_counter_ns()
                    try:
                        return await fn(*args, **kwargs)
                    finally:
                        self.add(label, t)
                return wrapped
            mp.setattr(owner, name, wrap_async(original, key))
        original_reserve = VoiceBudget.reserve_in_transaction
        def reserve(*args, **kwargs):
            t = time.perf_counter_ns()
            try:
                return original_reserve(*args, **kwargs)
            finally:
                self.add("budget_reserve", t)
        mp.setattr(VoiceBudget, "reserve_in_transaction", staticmethod(reserve))
        original_connect = sqlite3.connect
        profile = self

        class TimedConnection(sqlite3.Connection):
            def execute(self, sql, *args, **kwargs):
                t = time.perf_counter_ns()
                try:
                    return super().execute(sql, *args, **kwargs)
                finally:
                    profile.add("sql_execute", t)
            def __exit__(self, *args):
                t = time.perf_counter_ns()
                try:
                    return super().__exit__(*args)
                finally:
                    profile.add("sql_transaction_exit", t)
            def close(self):
                t = time.perf_counter_ns()
                try:
                    return super().close()
                finally:
                    profile.add("sql_close", t)

        def connect(*args, **kwargs):
            t = time.perf_counter_ns()
            try:
                kwargs.setdefault("factory", TimedConnection)
                return original_connect(*args, **kwargs)
            finally:
                self.add("sql_connect", t)

        mp.setattr(sqlite3, "connect", connect)
        original_fsync = os.fsync
        def fsync(fd):
            t = time.perf_counter_ns()
            try:
                return original_fsync(fd)
            finally:
                self.add("fsync", t)
        mp.setattr(os, "fsync", fsync)

    def add(self, label, start_ns):
        if self.enabled:
            elapsed = (time.perf_counter_ns() - start_ns) / 1e6
            with self.lock:
                row = self.values[label]
                row[0] += 1
                row[1] += elapsed
                row[2] = max(row[2], elapsed)

    def drain(self):
        with self.lock:
            values = {key: {"count": row[0], "total_ms": round(row[1], 3),
                            "max_ms": round(row[2], 3)} for key, row in self.values.items()}
            self.values.clear()
        return values


def _checkpoint(stand, probe, calls, seen, raw_ttfa, index):
    loop = asyncio.get_running_loop()
    proactor = getattr(loop, "_proactor", None)
    return {"index": index, **process_memory(), "handles": _count_handles()[0],
            "handle_types": _handle_types(),
            "threads": len(threading.enumerate()),
            "proactor_pending": len(getattr(proactor, "_cache", {})) if proactor else None,
            "live_observed_objects": {key: len(refs) for key, refs in probe.weak.items()},
            "python_owned_bytes": {
                "sample_history": _deep_bytes(probe.samples.items) if isinstance(probe.samples, History) else _deep_bytes(probe.samples),
                "call_history": _deep_bytes(calls.items),
                "crm_emulator": _deep_bytes(stand.comments),
                "correlation_and_ttfa": _deep_bytes((seen, raw_ttfa)),
            }}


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
        self.weak = {key: weakref.WeakSet() for key in ("bridge", "esl", "http")}
        self.started = time.perf_counter()
        self.cpu_start = time.process_time()
        for cls, bucket, key in ((MediaBridge, self.bridges, "bridge"),
                                 (LegacyESLClient, self.clients, "esl"),
                                 (aiohttp.ClientSession, self.http, "http")):
            original = cls.__init__
            def observe(obj, *args, _original=original, _bucket=bucket,
                        _weak=self.weak[key], **kwargs):
                _original(obj, *args, **kwargs)
                _bucket.append(obj)
                _weak.add(obj)
            monkeypatch.setattr(cls, "__init__", observe)

    def sample(self, stand=None, *, phase="during", index=None):
        handles, kind = _count_handles()
        sample = {"elapsed_s": round(time.perf_counter() - self.started, 4),
                  "cpu_s": round(time.process_time() - self.cpu_start, 4),
                  **process_memory(), "handles": handles, "handle_kind": kind,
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

    @staticmethod
    def _provider_accept_tasks(stand):
        """Windows Proactor rotates the accept future of the *one* live provider listener.

        Match by the actual future of that socket, not by coroutine/task name.
        No other accept task is excluded, and after stop even these must end.
        """
        loop = asyncio.get_running_loop()
        futures = getattr(loop, "_accept_futures", {})
        owned = {futures[sock.fileno()] for site in stand._runner.sites
                 for sock in site._server.sockets if sock.fileno() in futures} if stand._runner else set()
        return {task for task in asyncio.all_tasks()
                if getattr(task.get_coro(), "cr_frame", None) is not None
                and any(task.get_coro().cr_frame.f_locals.get("future") is future for future in owned)}

    @staticmethod
    async def assert_tasks_closed(baseline, stand=None):
        def pending():
            infrastructure = Probe._provider_accept_tasks(stand) if stand is not None else set()
            return set(asyncio.all_tasks()) - baseline - infrastructure
        deadline = asyncio.get_running_loop().time() + 2
        while pending() and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(.01)
        assert not pending(), [repr(task) for task in pending()]

    async def assert_closed(self, stand, baseline):
        await self.assert_tasks_closed(baseline, stand)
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
    history_mode = os.getenv("D06_HISTORY_MODE", "memory")
    assert history_mode in ("memory", "stream")
    calls = History(tmp_path / "calls.jsonl" if history_mode == "stream" else None)
    probe.samples = History(tmp_path / "samples.jsonl" if history_mode == "stream" else None)
    raw_ttfa, seen = [], set()
    profile = PhaseProfile(monkeypatch)
    checkpoints = []
    observed = []
    original_report = staging_smoke.report

    def capture(*args, **kwargs):
        observed.extend(args[2].get("ttfa_samples_ms", []))
        t = time.perf_counter_ns()
        try:
            return original_report(*args, **kwargs)
        finally:
            profile.add("smoke_report", t)

    monkeypatch.setattr(staging_smoke, "report", capture)
    report = {"schema": "d06-endurance-v1", "platform": platform.platform(),
              "python": platform.python_version(), "requested": sessions,
              "admission_limit": 1, "state": "shared_sqlite", "calls": calls,
              "samples": probe.samples, "history_mode": history_mode,
              "profile_enabled": profile.enabled, "checkpoints": checkpoints, "ok": False}
    original_tasks = set(asyncio.all_tasks())
    await stand.start()
    gc.collect()
    before = probe.sample(stand, phase="baseline")
    checkpoints.append(_checkpoint(stand, probe, calls, seen, raw_ttfa, 0))
    watch = asyncio.create_task(probe.watch(stand))
    baseline = set(asyncio.all_tasks())
    start = time.perf_counter()
    try:
        for index in range(sessions):
            cycle_start = time.perf_counter_ns()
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
            row = {"index": index + 1, "released": False, "resources_closed": False}
            calls.append(row)
            try:
                result = await asyncio.wait_for(staging_smoke.run(stand.args), 25)
                assert peer.peer_task is not None
                await asyncio.wait_for(peer.peer_task, 5)
            except BaseException as exc:
                row["error_type"] = type(exc).__name__
                row.update(uuid=peer.uuid, originate=sum(c.startswith("originate ") for c in peer.commands),
                           crm_writes=stand.crm_calls.count("crm.timeline.comment.add"),
                           elapsed_ms=round((time.perf_counter()-started)*1000, 3))
                raise
            finally:
                await stand.close_session()
                # Per-peer monkeypatch must not retain old peers over 1000 calls.
                peer.event = original_event
            elapsed = (time.perf_counter() - started) * 1000
            uid = peer.uuid
            originates = sum(c.startswith("originate ") for c in peer.commands)
            crm_writes = stand.crm_calls.count("crm.timeline.comment.add")
            row.update({"uuid": uid, "elapsed_ms": round(elapsed, 3),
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
            t = time.perf_counter_ns()
            gc.collect()
            profile.add("gc_collect", t)
            probe.sample(stand, phase="after_call", index=index + 1)
            row["whole_iteration_ms"] = round((time.perf_counter_ns()-cycle_start)/1e6, 3)
            row["phase_profile"] = profile.drain()
            if index == 0 or (index+1) % 100 == 0 or index+1 == sessions:
                checkpoints.append(_checkpoint(stand, probe, calls, seen, raw_ttfa, index+1))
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
        teardown_error = None
        try:
            await Probe.assert_tasks_closed(original_tasks)
        except AssertionError as exc:
            teardown_error = exc
            report["ok"] = False
            report["teardown_failure"] = str(exc)
        gc.collect()
        after = probe.sample(stand, phase="final")
        elapsed = time.perf_counter() - start
        # The final RSS/handle snapshot precedes materialization of streamed history.
        report["before_materialize"] = _checkpoint(stand, probe, calls, seen, raw_ttfa, len(calls))
        calls = calls.finish()
        probe.samples = probe.samples.finish()
        report["calls"], report["samples"] = calls, probe.samples
        post = [s for s in probe.samples if s["phase"] == "after_call"]
        fields = ("rss_bytes", "private_bytes", "handles", "tasks", "media_ws", "http_sessions",
                  "esl_connections", "peer_connections")
        peaks = {field: max((s[field] for s in probe.samples if s[field] is not None), default=None)
                 for field in fields}
        report.update(elapsed_s=round(elapsed, 3),
                      cpu_s=round(time.process_time() - probe.cpu_start, 3),
                      cpu_pct_one_core=round(100 * (time.process_time() - probe.cpu_start) /
                                             max(time.perf_counter() - probe.started, .001), 2),
                      baseline=before, final=after, peaks=peaks,
                      attempted=len(calls), completed=sum("result" in c for c in calls),
                      successful=sum(c.get("result") == "NORMAL_CLEARING" and c.get("crm") == "confirmed" for c in calls),
                      failed=sum(c.get("result") != "NORMAL_CLEARING" or c.get("crm") != "confirmed" for c in calls),
                      not_attempted=sessions-len(calls),
                      duplicate_originate=sum(max(0, c.get("originate", 0) - 1) for c in calls),
                      duplicate_crm=sum(max(0, c.get("crm_writes", 0) - 1) for c in calls),
                      duplicate_uuid=len([c for c in calls if c.get("uuid")])-len({c["uuid"] for c in calls if c.get("uuid")}),
                      unresolved_slots=sum(not c["released"] and c.get("originate", 0) > 0 for c in calls),
                      resource_cleanup_failures=sum(not c["resources_closed"] for c in calls),
                      call_latency=_percentiles([c["elapsed_ms"] for c in calls if "elapsed_ms" in c]),
                      ttfa=_percentiles(raw_ttfa),
                      rss_after_calls=[s["rss_bytes"] for s in post],
                      handles_after_calls=[s["handles"] for s in post])
        blocks = []
        for offset in range(0, len(calls), 100):
            block = calls[offset:offset+100]
            phases = defaultdict(list)
            for row in block:
                for key, value in row.get("phase_profile", {}).items():
                    phases[key].append(value["total_ms"])
            blocks.append({"first": offset+1, "last": offset+len(block),
                           "cycle": _percentiles([r["elapsed_ms"] for r in block if "elapsed_ms" in r]),
                           "iteration": _percentiles([r["whole_iteration_ms"] for r in block if "whole_iteration_ms" in r]),
                           "phases": {key: _percentiles(values) for key, values in phases.items()}})
        report["scaling_blocks"] = blocks
        # Isolate test-owned data by dropping it after durable equality checks,
        # then sample again. No production state or DB row is deleted.
        report["after_materialize"] = process_memory()
        stand.comments.clear()
        stand.provider_calls.clear()
        stand.crm_calls.clear()
        raw_ttfa.clear()
        seen.clear()
        gc.collect()
        report["after_emulator_release"] = {**process_memory(), "handles": _count_handles()[0],
                                             "threads": len(threading.enumerate()),
                                             "handle_types": _handle_types()}
        # Diagnostic only, after all ordinary call cleanup checks and
        # primary final sample: the per-test loop is about to be retired.
        # This separates its default worker pool from call-owned resources.
        await asyncio.get_running_loop().shutdown_default_executor()
        gc.collect()
        report["after_executor_shutdown"] = {**process_memory(), "handles": _count_handles()[0],
                                             "threads": len(threading.enumerate()),
                                             "handle_types": _handle_types()}
        _write_report(report, "endurance-" + str(sessions))
        if teardown_error is not None:
            raise teardown_error


@pytest.mark.asyncio
async def test_d06_measured_overload(tmp_path, monkeypatch, environment):
    """Measure actual rejected admissions above the durable one-call limit."""
    import copy

    contenders = int(os.getenv("D06_OVERLOAD_ATTEMPTS", "8"))
    assert 2 <= contenders <= 1000
    stand = D01Stand(tmp_path, monkeypatch, shared_sessions=2)
    probe = Probe(monkeypatch)
    original_tasks = set(asyncio.all_tasks())
    await stand.start()
    await stand.begin()
    peer = stand.peer
    original = peer.event
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    first = None
    report = {"schema": "d06-overload-v1", "admission_limit": 1,
              "requested_contenders": contenders, "calls": calls, "samples": probe.samples,
              "ok": False}

    async def hold(name, extra):
        if name == "CHANNEL_ANSWER":
            entered.set()
            await release.wait()
        await original(name, extra)

    peer.event = hold
    watch = asyncio.create_task(probe.watch(stand))
    baseline = set(asyncio.all_tasks())
    start = time.perf_counter()
    try:
        first = asyncio.create_task(staging_smoke.run(stand.args))
        await asyncio.wait_for(entered.wait(), 5)
        uid = peer.uuid
        before = list(peer.commands)
        store = ProviderStateStore(stand.args.state)

        async def reject(index):
            args = copy.copy(stand.args)
            then = time.perf_counter()
            with pytest.raises(staging_smoke.SmokeFailure) as error:
                await asyncio.wait_for(staging_smoke.run(args), 15)
            assert "unreconciled session" in str(error.value.__cause__)
            return {"index": index, "latency_ms": round((time.perf_counter()-then)*1000, 3)}

        # Bound concurrent tasks in batches; all still contend with the
        # same active call and same DB, not isolated per-request databases.
        for offset in range(0, contenders, 32):
            calls.extend(await asyncio.gather(*(reject(i) for i in
                         range(offset, min(offset + 32, contenders)))))
        assert len(calls) == contenders
        assert peer.commands == before and not stand.crm_calls
        with store.transaction() as st:
            assert st.active is not None and st.active[0] == uid
        with store._db() as db:
            assert db.execute("SELECT session_id FROM voice_budget_call").fetchall() == [(uid,)]
        release.set()
        result = await asyncio.wait_for(first, 25)
        assert result["bitrix24_status"] == "confirmed"
        await asyncio.wait_for(peer.peer_task, 5)
        await stand.close_session()
        await probe.assert_closed(stand, baseline)
        with store.transaction() as st:
            assert st.active is None
        then = time.perf_counter()
        second = await stand.run(timeout=25)
        assert second["bitrix24_status"] == "confirmed"
        assert stand.peer.uuid != uid
        recovery_ms = (time.perf_counter() - then) * 1000
        await probe.assert_closed(stand, baseline)
        with store._db() as db:
            assert db.execute("SELECT count(*) FROM staging_budget_terminal").fetchone()[0] == 2
            assert db.execute("SELECT count(*) FROM staging_smoke_outbox WHERE status='confirmed'").fetchone()[0] == 2
        report.update(ok=True, rejected=contenders, admitted=2,
                      extra_originate=0, extra_budget_reservations=0, extra_crm=0,
                      peak_active_slots=1, recovery_call_ms=round(recovery_ms, 3))
    finally:
        release.set()
        if first is not None and not first.done():
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
        await stand.close_session()
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
        await stand.stop()
        await Probe.assert_tasks_closed(original_tasks)
        report.update(elapsed_s=round(time.perf_counter()-start, 3),
                      rejected_observed=len(calls),
                      rejection_latency=_percentiles([c["latency_ms"] for c in calls]),
                      final=probe.sample(stand, phase="final"))
        _write_report(report, "overload")


@pytest.mark.asyncio
async def test_d06_measured_random_faults(tmp_path, monkeypatch, environment):
    """Seeded randomized order: actual HTTP 503/native error/TCP abort and CRM recovery."""
    import random
    from aiohttp import web
    from core import smoke_crm
    from middleware import bitrix

    rounds = int(os.getenv("D06_FAULT_ROUNDS", "1"))
    seed = int(os.getenv("D06_FAULT_SEED", "20261215"))
    assert 1 <= rounds <= 100
    rng = random.Random(seed)
    plan = ["stt", "llm", "tts", "crm", "network"] * rounds
    rng.shuffle(plan)
    cases = []
    report = {"schema": "d06-random-faults-v1", "seed": seed, "plan": plan,
              "calls": cases, "ok": False}
    started = time.perf_counter()
    try:
        for index, fault in enumerate(plan, 1):
            directory = tmp_path / ("fault" + str(index))
            directory.mkdir(mode=0o700)
            with monkeypatch.context() as mp:
                stand = D01Stand(directory, mp)
                probe = Probe(mp)
                hits, dropped = [], []
                original_llm, original_tts, original_crm = stand._llm, stand._tts, stand._crm
                failed_at = []

                def hit():
                    hits.append(fault)
                    failed_at.append(time.perf_counter())

                async def llm(request):
                    if fault == "llm":
                        await request.json()
                        hit()
                        return web.Response(status=503)
                    return await original_llm(request)

                async def tts(request):
                    if fault == "tts" and any(kind == "llm" for kind, _ in stand.provider_calls):
                        await request.json()
                        hit()
                        return web.Response(status=503)
                    return await original_tts(request)

                async def crm(request):
                    if fault == "crm" and not hits and request.match_info["method"] == "crm.timeline.comment.get":
                        await request.json()
                        hit()
                        stand.crm_calls.append("crm.timeline.comment.get")
                        return web.Response(status=503)
                    return await original_crm(request)

                mp.setattr(stand, "_llm", llm)
                mp.setattr(stand, "_tts", tts)
                mp.setattr(stand, "_crm", crm)
                original_tasks = set(asyncio.all_tasks())
                await stand.start()
                await stand.begin()
                peer = stand.peer
                original_event = peer.event

                async def event(name, extra):
                    if fault != "crm" and name in ("CHANNEL_HANGUP", "CHANNEL_DESTROY"):
                        dropped.append(name)
                        return
                    await original_event(name, extra)

                mp.setattr(peer, "event", event)
                if fault == "stt":
                    def unavailable(samples, state):
                        hit()
                        raise ConnectionError("synthetic native STT unavailable")
                    mp.setattr(stand.native, "forward", unavailable)
                elif fault == "network":
                    delay = rng.uniform(.02, .15)

                    async def disconnect(url):
                        async with aiohttp.ClientSession() as http, http.ws_connect(
                                url, headers={"Authorization": peer.token}) as ws:
                            greeting = await ws.receive(timeout=4)
                            assert greeting.type == aiohttp.WSMsgType.BINARY and greeting.data
                            peer.played.extend(greeting.data)
                            await asyncio.sleep(delay)
                            hit()
                            ws._response.connection.transport.abort()

                    mp.setattr(peer, "media", disconnect)
                watch = asyncio.create_task(probe.watch(stand))
                baseline = set(asyncio.all_tasks())
                then = time.perf_counter()
                row = {"index": index, "fault": fault, "resource_cleanup_ok": False}
                cases.append(row)
                try:
                    with pytest.raises(staging_smoke.SmokeFailure) as error:
                        await asyncio.wait_for(staging_smoke.run(stand.args), 25)
                    end = time.perf_counter()
                    assert hits and len(failed_at) >= 1
                    assert not isinstance(error.value.__cause__, asyncio.CancelledError)
                    assert sum(c.startswith("originate ") for c in peer.commands) == 1
                    uid = peer.uuid
                    store = ProviderStateStore(stand.args.state)
                    with store.transaction() as st:
                        active = st.active
                    with store._db() as db:
                        assert db.execute("SELECT session_id FROM voice_budget_call").fetchall() == [(uid,)]
                        terminal = db.execute("SELECT session_id FROM staging_budget_terminal").fetchall()
                    row.update(uuid=uid, error_type=type(error.value.__cause__).__name__,
                               call_latency_ms=round((end-then)*1000, 3),
                               fault_to_stop_ms=round((end-failed_at[0])*1000, 3),
                               crm_before=error.value.result["bitrix24_status"],
                               active_slots=int(active is not None), originate=1,
                               fault_injections=len(hits))
                    recovery_start = time.perf_counter()
                    if fault == "crm":
                        assert active is None and terminal == [(uid,)]
                        assert smoke_crm.state(store, uid) == "sending"
                        assert stand.crm_calls.count("crm.timeline.comment.add") == 1
                        client = bitrix.Bitrix24Client()
                        try:
                            await smoke_crm.reconcile(store, client, uid, stand.args, os.environ, "91")
                        finally:
                            await client.close()
                        assert smoke_crm.state(store, uid) == "confirmed"
                        assert stand.crm_calls.count("crm.timeline.comment.add") == 1
                        row["recovery"] = "crm_read_only_confirmed"
                    else:
                        assert active is not None and active[0] == uid
                        assert not terminal and not stand.crm_calls
                        assert error.value.result["termination_cause"] == "unconfirmed"
                        commands = list(peer.commands)
                        with pytest.raises(staging_smoke.SmokeFailure) as retry:
                            await asyncio.wait_for(staging_smoke.run(stand.args), 5)
                        assert "unreconciled session" in str(retry.value.__cause__)
                        assert peer.commands == commands
                        row["recovery"] = "retry_blocked_unresolved"
                    row.update(recovery_or_block_ms=round((time.perf_counter()-recovery_start)*1000, 3),
                               crm_writes=stand.crm_calls.count("crm.timeline.comment.add"))
                finally:
                    try:
                        await stand.close_session()
                        await probe.assert_closed(stand, baseline)
                        row["resource_cleanup_ok"] = True
                    finally:
                        watch.cancel()
                        await asyncio.gather(watch, return_exceptions=True)
                        await stand.stop()
                        await Probe.assert_tasks_closed(original_tasks)
                    row["final"] = probe.sample(stand, phase="final")
                    row["peaks"] = {key: max((s[key] for s in probe.samples if s[key] is not None),
                                              default=None) for key in ("rss_bytes", "handles", "tasks",
                                                                       "media_ws", "http_sessions",
                                                                       "esl_connections", "peer_connections")}
        report["ok"] = True
    finally:
        report.update(elapsed_s=round(time.perf_counter()-started, 3), executed=len(cases),
                      failed_calls=sum("error_type" in c for c in cases),
                      crm_recovered=sum(c.get("recovery") == "crm_read_only_confirmed" for c in cases),
                      retained_unresolved=sum(c.get("recovery") == "retry_blocked_unresolved" for c in cases),
                      resource_cleanup_failures=sum(not c["resource_cleanup_ok"] for c in cases),
                      fault_to_stop=_percentiles([c["fault_to_stop_ms"] for c in cases if "fault_to_stop_ms" in c]),
                      recovery_or_block=_percentiles([c["recovery_or_block_ms"] for c in cases if "recovery_or_block_ms" in c]))
        _write_report(report, "random-faults")


def test_d06_stream_history_preserves_mutated_rows(tmp_path):
    memory = History()
    stream = History(tmp_path / "history.jsonl")
    for index in range(120):
        left = {"index": index, "ok": False}
        right = dict(left)
        memory.append(left)
        stream.append(right)
        memory[-1]["ok"] = stream[-1]["ok"] = True
    assert len(memory) == len(stream) == 120
    assert stream.items is None
    assert stream.finish() == memory.finish()
