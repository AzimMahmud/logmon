"""Command line entry point: serve."""

from __future__ import annotations

import argparse
import logging

from logmon.config import get_settings


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn

    from logmon.api import create_default_app

    get_settings()  # fail early on invalid settings
    uvicorn.run(create_default_app(), host=args.host, port=args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="logmon", description="Log query API")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the REST API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    return args.func(args)
