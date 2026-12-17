"""Plugin entrypoint for the Voice Scenario Studio service."""
from __future__ import annotations


def create_app():
    from plugin_runtime.server import install_channel
    from voice_studio.app import create_app as create_studio_app

    app = create_studio_app()
    install_channel(app, "studio")
    return app
