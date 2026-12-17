"""Command line interface for plugin runtime and channel diagnostics."""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from .client import ChannelClient
from .config import config_path_from_env, load_plugins_config
from .protocol import ChannelRemoteError, parse_peers_env
from .runner import serve_plugin, serve_profile


def _list(config_path: str | None) -> int:
    config = load_plugins_config(config_path)
    print(f"config: {config_path or config_path_from_env()}")
    for name, profile in config.profiles.items():
        print(f"profile {name}: {', '.join(profile)}")
    for name, spec in config.plugins.items():
        print(f"plugin {name}: {spec.description or '(no description)'}")
        print(f"  app: {spec.app}")
        print(f"  listen: {spec.host_env}={spec.host_value()} {spec.port_env}={spec.port_value()}")
    return 0


def _rpc(args: argparse.Namespace) -> int:
    try:
        config = ChannelClient.from_env("cli")
        peers = parse_peers_env()
        if args.peer.startswith(("http://", "https://")):
            peers[args.peer] = args.peer.rstrip("/")
        client = ChannelClient(config, peers)
        params = json.loads(args.params)
        if not isinstance(params, dict):
            raise ValueError("--params must be a JSON object")
        result = asyncio.run(
            client.rpc(
                args.plugin,
                args.method,
                params,
                peer=args.peer,
            )
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ChannelRemoteError, ValueError, KeyError, RuntimeError) as exc:
        print(f"channel error: {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m plugin_runtime",
        description="Run plugin deployment profiles and test the signed channel.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="path to plugins.yaml (default: config/plugins.yaml or PCL_PLUGINS_CONFIG)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="show configured plugins and profiles")

    serve = sub.add_parser("serve", help="run every plugin in a profile")
    serve.add_argument("profile")

    serve_one = sub.add_parser("_serve", help=argparse.SUPPRESS)
    serve_one.add_argument("plugin")

    rpc = sub.add_parser("rpc", help="call a signed channel method")
    rpc.add_argument("--peer", required=True, help="peer name from PCL_PEERS or an http(s) URL")
    rpc.add_argument("--plugin", required=True)
    rpc.add_argument("--method", required=True)
    rpc.add_argument("--params", default="{}")

    args = parser.parse_args(argv)
    if args.command == "list":
        return _list(args.config)
    if args.command == "serve":
        return serve_profile(args.profile, args.config)
    if args.command == "_serve":
        return serve_plugin(args.plugin, args.config)
    if args.command == "rpc":
        return _rpc(args)
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
