"""Plugin entrypoint for the voice/telephony service."""
from __future__ import annotations


def create_app():
    from middleware.app import create_app as create_voice_app
    from plugin_runtime.server import install_channel

    app = create_voice_app()
    install_channel(app, "voice")
    return app
