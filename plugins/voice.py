"""Plugin entrypoint for the voice/telephony service."""
from __future__ import annotations


def create_app():
    from middleware.app import create_app as create_voice_app
    from plugin_runtime.server import install_channel
    from plugins.legacy_voice import LegacyCallManager, legacy_channel_handlers

    app = create_voice_app()
    manager = LegacyCallManager.from_env()
    app.state.legacy_call_manager = manager
    install_channel(app, "voice", legacy_channel_handlers(manager))
    return app
