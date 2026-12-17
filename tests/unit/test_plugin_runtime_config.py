"""Tests for plugin deployment profiles and environment overrides."""
import importlib

import pytest

from plugin_runtime.config import load_plugins_config


def test_checked_in_profiles_cover_all_and_split_modes():
    config = load_plugins_config()
    assert [spec.name for spec in config.resolve("all")] == ["studio", "voice"]
    assert [spec.name for spec in config.resolve("studio")] == ["studio"]
    assert [spec.name for spec in config.resolve("voice")] == ["voice"]
    assert config.plugin("studio").app == "plugins.studio:create_app"
    assert config.plugin("voice").app == "plugins.voice:create_app"


def test_declared_app_factories_are_importable():
    config = load_plugins_config()
    for name, spec in config.plugins.items():
        module_name, attribute = spec.app.split(":", 1)
        module = importlib.import_module(module_name)
        assert callable(getattr(module, attribute)), name


def test_plugin_app_factories_build_without_channel(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_DB_PATH", str(tmp_path / "studio.db"))
    monkeypatch.setenv("STUDIO_STAGING_STATE_PATH", str(tmp_path / "staging.db"))
    monkeypatch.setenv("STATE", str(tmp_path / "state.db"))
    monkeypatch.setenv("DB_PATH", str(tmp_path / "unused.db"))
    monkeypatch.setenv("STUDIO_GENERATION_PROVIDER", "mock")
    monkeypatch.setenv("STUDIO_ALLOW_EXTERNAL_GENERATION", "0")
    monkeypatch.delenv("PCL_NODE_ID", raising=False)
    monkeypatch.delenv("PCL_CHANNEL_SECRET", raising=False)

    from plugins.studio import create_app as create_studio_app
    from plugins.voice import create_app as create_voice_app

    studio = create_studio_app()
    voice = create_voice_app()
    assert studio is not None
    assert voice is not None


def test_unknown_profile_and_plugin_are_rejected():
    config = load_plugins_config()
    with pytest.raises(ValueError):
        config.resolve("does-not-exist")
    with pytest.raises(ValueError):
        config.plugin("does-not-exist")


def test_plugin_host_and_port_can_be_overridden_by_env(monkeypatch):
    config = load_plugins_config()
    studio = config.plugin("studio")
    monkeypatch.setenv("STUDIO_PORT", "18081")
    monkeypatch.setenv("STUDIO_HOST", "127.0.0.1")
    assert studio.port_value() == 18081
    assert studio.host_value() == "127.0.0.1"
    monkeypatch.setenv("STUDIO_PORT", "not-a-port")
    with pytest.raises(ValueError):
        studio.port_value()
