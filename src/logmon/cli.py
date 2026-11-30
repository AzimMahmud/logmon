"""Command line entry points: init-db, collect, notify, serve."""

from __future__ import annotations

import argparse
import logging
import time

from sqlalchemy.engine import make_url

from logmon.collector import FileCollector
from logmon.config import Settings, get_settings
from logmon.db import init_db, make_engine, make_session_factory
from logmon.notifier import deliver_pending
from logmon.rules import RuleEngine


def _runtime(settings: Settings):
    engine = make_engine(settings.database_url)
    return engine, make_session_factory(engine)


def _wait_for_database(engine, attempts: int = 30, delay: float = 2.0) -> None:
    """Databases in containers can accept TCP later than the health check suggests."""
    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    for attempt in range(1, attempts + 1):
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            return
        except OperationalError as exc:
            if attempt == attempts:
                raise
            logging.getLogger("logmon").warning(
                "database not ready (attempt %d/%d): %s", attempt, attempts, exc.orig
            )
            time.sleep(delay)


def cmd_init_db(settings: Settings, _args: argparse.Namespace) -> int:
    engine, _ = _runtime(settings)
    _wait_for_database(engine)
    init_db(engine)
    print(f"database initialised: {make_url(settings.database_url).render_as_string(hide_password=True)}")
    return 0


def cmd_collect(settings: Settings, args: argparse.Namespace) -> int:
    _, sessions = _runtime(settings)
    engine_rules = RuleEngine(settings)
    collector = FileCollector(
        sessions,
        settings.log_glob,
        batch_size=settings.batch_size,
        max_read_bytes=settings.max_read_bytes,
        hooks=[engine_rules],
    )
    while True:
        stored = collector.collect_once()
        if stored:
            logging.getLogger("logmon").info("stored %d events", stored)
        if args.once:
            return 0
        time.sleep(args.interval)


def cmd_notify(settings: Settings, args: argparse.Namespace) -> int:
    _, sessions = _runtime(settings)
    while True:
        counts = deliver_pending(sessions, settings)
        logging.getLogger("logmon").info("notifications: %s", counts)
        if args.once:
            return 0
        time.sleep(args.interval)


def cmd_serve(settings: Settings, args: argparse.Namespace) -> int:
    import uvicorn

    from logmon.api import create_app

    _, sessions = _runtime(settings)
    uvicorn.run(create_app(sessions), host=args.host, port=args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="logmon", description="Centralized log monitoring")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="create the database tables").set_defaults(func=cmd_init_db)

    collect = sub.add_parser("collect", help="read rsyslog files into the database")
    collect.add_argument("--once", action="store_true", help="process once and exit")
    collect.add_argument("--interval", type=float, default=5.0, help="seconds between passes")
    collect.set_defaults(func=cmd_collect)

    notify = sub.add_parser("notify", help="send pending email notifications")
    notify.add_argument("--once", action="store_true")
    notify.add_argument("--interval", type=float, default=30.0)
    notify.set_defaults(func=cmd_notify)

    serve = sub.add_parser("serve", help="run the REST API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    return args.func(get_settings(), args)
