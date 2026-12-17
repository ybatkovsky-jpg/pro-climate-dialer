"""Plugin/channel runtime for single-host and split deployments.

The package is intentionally independent of the dialer and Studio domains:
plugins own their applications and register channel methods, while this
package supplies the versioned, authenticated control channel.
"""

from .protocol import (
    CHANNEL_PREFIX,
    INFO_PATH,
    PROTOCOL_VERSION,
    RPC_PATH,
    ChannelConfig,
    ChannelError,
    ChannelRemoteError,
)

__all__ = [
    "CHANNEL_PREFIX",
    "INFO_PATH",
    "PROTOCOL_VERSION",
    "RPC_PATH",
    "ChannelConfig",
    "ChannelError",
    "ChannelRemoteError",
]
