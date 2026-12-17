"""Run one plugin process or a whole deployment profile."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import uvicorn

from .config import PluginSpec, config_path_from_env, load_plugins_config


def _serve_spec(spec: PluginSpec) -> None:
    uvicorn.run(
        spec.app,
        factory=True,
        host=spec.host_value(),
        port=spec.port_value(),
        log_level=os.getenv("PCL_HTTP_LOG_LEVEL", "info"),
    )


def serve_plugin(name: str, config_path: str | os.PathLike[str] | None = None) -> int:
    config = load_plugins_config(config_path)
    _serve_spec(config.plugin(name))
    return 0


def serve_profile(profile: str, config_path: str | os.PathLike[str] | None = None) -> int:
    config_file = Path(config_path) if config_path is not None else config_path_from_env()
    config = load_plugins_config(config_file)
    specs = config.resolve(profile)
    if len(specs) == 1:
        _serve_spec(specs[0])
        return 0

    children: list[subprocess.Popen[bytes]] = []
    try:
        for spec in specs:
            children.append(subprocess.Popen([
                sys.executable,
                "-m",
                "plugin_runtime",
                "--config",
                str(config_file.resolve()),
                "_serve",
                spec.name,
            ]))
        while any(child.poll() is None for child in children):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
    return 0
