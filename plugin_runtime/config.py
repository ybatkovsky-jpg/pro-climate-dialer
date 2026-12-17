"""Plugin manifests and deployment profile configuration."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "plugins.yaml"
CONFIG_ENV = "PCL_PLUGINS_CONFIG"


@dataclass(frozen=True)
class PluginSpec:
    name: str
    app: str
    description: str
    host_env: str
    host: str
    port_env: str
    port: int

    def host_value(self) -> str:
        return os.getenv(self.host_env, self.host)

    def port_value(self) -> int:
        raw = os.getenv(self.port_env, str(self.port))
        try:
            value = int(raw)
        except ValueError as exc:
            raise ValueError(f"{self.port_env} must be an integer") from exc
        if not 1 <= value <= 65535:
            raise ValueError(f"{self.port_env} must be between 1 and 65535")
        return value


@dataclass(frozen=True)
class PluginsConfig:
    plugins: Mapping[str, PluginSpec]
    profiles: Mapping[str, tuple[str, ...]]

    def plugin(self, name: str) -> PluginSpec:
        try:
            return self.plugins[name]
        except KeyError:
            raise ValueError(
                f"unknown plugin {name!r}; available: {', '.join(sorted(self.plugins))}"
            ) from None

    def resolve(self, profile: str) -> tuple[PluginSpec, ...]:
        try:
            names = self.profiles[profile]
        except KeyError:
            raise ValueError(
                f"unknown profile {profile!r}; available: {', '.join(sorted(self.profiles))}"
            ) from None
        return tuple(self.plugin(name) for name in names)


def config_path_from_env() -> Path:
    raw = os.getenv(CONFIG_ENV)
    return Path(raw) if raw else DEFAULT_CONFIG_PATH


def _require_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def load_plugins_config(path: os.PathLike[str] | str | None = None) -> PluginsConfig:
    """Load and validate ``config/plugins.yaml``."""
    config_path = Path(path) if path is not None else config_path_from_env()
    try:
        data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise FileNotFoundError(f"plugin config not found: {config_path}") from None
    except yaml.YAMLError as exc:
        raise ValueError(f"plugin config is not valid YAML: {config_path}") from exc
    if not isinstance(data, dict):
        raise ValueError("plugin config must be a mapping")
    if data.get("version") != 1:
        raise ValueError("plugin config version must be 1")

    raw_plugins = data.get("plugins")
    if not isinstance(raw_plugins, dict) or not raw_plugins:
        raise ValueError("plugin config must contain a non-empty plugins mapping")
    plugins: dict[str, PluginSpec] = {}
    for name, raw in raw_plugins.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("plugin name must be a non-empty string")
        if not isinstance(raw, dict):
            raise ValueError(f"plugin {name!r} must be a mapping")
        app = _require_str(raw.get("app"), f"plugin {name!r} app")
        if ":" not in app:
            raise ValueError(f"plugin {name!r} app must use 'module:factory' syntax")
        description = raw.get("description", "")
        if not isinstance(description, str):
            raise ValueError(f"plugin {name!r} description must be a string")
        host_env = _require_str(
            raw.get("host_env", f"{name.upper()}_HOST"), f"plugin {name!r} host_env"
        )
        host = _require_str(
            raw.get("host", "127.0.0.1"), f"plugin {name!r} host"
        )
        port_env = _require_str(
            raw.get("port_env", f"{name.upper()}_PORT"), f"plugin {name!r} port_env"
        )
        port = raw.get("port")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError(f"plugin {name!r} port must be an integer 1-65535")
        plugins[name] = PluginSpec(
            name=name,
            app=app,
            description=description,
            host_env=host_env,
            host=host,
            port_env=port_env,
            port=port,
        )

    raw_profiles = data.get("profiles")
    if not isinstance(raw_profiles, dict) or not raw_profiles:
        raise ValueError("plugin config must contain a non-empty profiles mapping")
    profiles: dict[str, tuple[str, ...]] = {}
    for name, raw in raw_profiles.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("profile name must be a non-empty string")
        if not isinstance(raw, dict) or not isinstance(raw.get("plugins"), list):
            raise ValueError(f"profile {name!r} must contain a plugins list")
        plugin_names = raw["plugins"]
        if not plugin_names:
            raise ValueError(f"profile {name!r} must not be empty")
        seen: set[str] = set()
        resolved: list[str] = []
        for plugin_name in plugin_names:
            if not isinstance(plugin_name, str) or plugin_name not in plugins:
                raise ValueError(
                    f"profile {name!r} references unknown plugin {plugin_name!r}"
                )
            if plugin_name in seen:
                raise ValueError(f"profile {name!r} lists plugin {plugin_name!r} twice")
            seen.add(plugin_name)
            resolved.append(plugin_name)
        profiles[name] = tuple(resolved)
    return PluginsConfig(plugins=plugins, profiles=profiles)
