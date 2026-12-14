#!/usr/bin/env python3
"""Read-only preflight for the local voice laboratory (Windows/Linux/WSL).

No model downloads, GPU allocations, inference, SIP, or cloud requests.
Provider discovery is limited to fixed loopback HTTP endpoints.
"""
import argparse
import asyncio
import importlib.metadata
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys

import aiohttp


def gpu_report():
    executable = shutil.which("nvidia-smi")
    if not executable:
        return {"available": False, "reason": "nvidia-smi_not_found"}
    try:
        result = subprocess.run(
            [executable, "--query-gpu=index,name,memory.total,memory.used,memory.free,driver_version",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=True,
        )
        devices = []
        for line in result.stdout.splitlines():
            index, name, total, used, free, driver = [x.strip() for x in line.split(",")]
            devices.append({"index": int(index), "name": name, "total_mib": int(total),
                            "used_mib": int(used), "free_mib": int(free), "driver": driver})
        return {"available": bool(devices), "devices": devices}
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"available": False, "reason": type(exc).__name__}


def packages():
    result = {}
    for name in ("numpy", "aiohttp", "tone", "onnxruntime", "kenlm", "pyctcdecode"):
        try:
            result[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            result[name] = None
    return result


def artifacts(directory):
    result = {}
    for name in ("model.onnx", "kenlm.bin"):
        path = Path(directory) / name
        try:
            size = path.stat().st_size if path.is_file() else 0
        except OSError:
            size = 0
        result[name] = {"present": size > 0, "bytes": size}
    return result


async def model_inventory(session, port, path, key, name_key, expected):
    try:
        async with session.get(f"http://127.0.0.1:{port}{path}", allow_redirects=False) as response:
            if response.status != 200:
                return {"reachable": False, "reason": f"http_{response.status}"}
            body = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                body.extend(chunk)
                if len(body) > 1024 * 1024:
                    raise ValueError("inventory_too_large")
            data = json.loads(body)
            rows = data.get(key)
            if not isinstance(rows, list):
                raise ValueError("invalid_inventory")
            names = [row[name_key] for row in rows
                     if isinstance(row, dict) and isinstance(row.get(name_key), str)]
            return {"reachable": True, "expected_model_present": expected in names,
                    "model_count": len(names)}
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, AttributeError) as exc:
        return {"reachable": False, "reason": type(exc).__name__}


async def preflight(args):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5), trust_env=False) as session:
        ollama, tts = await asyncio.gather(
            model_inventory(session, args.ollama_port, "/api/tags", "models", "name", args.llm_model),
            model_inventory(session, args.tts_port, "/v1/models", "data", "id", args.tts_model),
        )
    gpu = await asyncio.to_thread(gpu_report)
    installed = packages()
    files = artifacts(args.tone_dir)
    checks = {
        "python_3_12_or_newer": sys.version_info >= (3, 12),
        "gpu_visible": gpu["available"],
        "tone_packages_present": all(installed[name] is not None for name in installed),
        "tone_artifacts_present": all(item["present"] for item in files.values()),
        "ollama_model_listed": ollama.get("expected_model_present", False),
        "tts_model_listed": tts.get("expected_model_present", False),
    }
    return {
        "mode": "read_only_local_preflight",
        "platform": platform.system(),
        "python": platform.python_version(),
        "gpu": gpu,
        "packages": installed,
        "tone_artifacts": files,
        "ollama": ollama,
        "tts": tts,
        "checks": checks,
        "prerequisites_present": all(checks.values()),
        "warning": "Inventory is not an inference test, license audit, CUDA compatibility or VRAM capacity guarantee.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tone-dir", required=True)
    parser.add_argument("--llm-model", required=True)
    parser.add_argument("--tts-model", required=True)
    parser.add_argument("--ollama-port", type=int, default=11434)
    parser.add_argument("--tts-port", type=int, default=8091)
    args = parser.parse_args()
    if not all(1 <= port <= 65535 for port in (args.ollama_port, args.tts_port)):
        parser.error("invalid port")
    report = asyncio.run(preflight(args))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["prerequisites_present"] else 2)


if __name__ == "__main__":
    main()
