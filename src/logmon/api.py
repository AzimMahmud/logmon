"""Read-only REST API for querying the logs that rsyslog stores in the database.

Note: no `from __future__ import annotations` here. FastAPI must evaluate the parameter
annotations, and the dependency type alias is defined locally inside create_app."""

import re
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from logmon.classification import classify
from logmon.config import get_settings
from logmon.db import SystemEvent, make_engine, make_session_factory

FACILITY_NAMES = (
    "kern", "user", "mail", "daemon", "auth", "syslog", "lpr", "news",
    "uucp", "cron", "authpriv", "ftp", "ntp", "security", "console", "solaris-cron",
    "local0", "local1", "local2", "local3", "local4", "local5", "local6", "local7",
)
SEVERITY_NAMES = ("emerg", "alert", "crit", "err", "warning", "notice", "info", "debug")

FacilityName = Literal[FACILITY_NAMES]
SeverityName = Literal[SEVERITY_NAMES]

# Categories are worked out when a row is read, so the database cannot filter on them.
_UNSUPPORTED_FILTERS = ("message_type", "category", "subcategory")

_TAG = re.compile(r"^(?P<program>[^\[:\s]*)(?:\[(?P<pid>[^\]]*)\])?")


def _name(names: tuple[str, ...], code: int | None) -> str | None:
    return names[code] if code is not None and 0 <= code < len(names) else None


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def create_app(
    session_factory: sessionmaker[Session], db_offset: timedelta = timedelta(0)
) -> FastAPI:
    app = FastAPI(title="Centralized Log Monitoring API", version="0.2.0")

    def get_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    SessionDep = Annotated[Session, Depends(get_session)]

    def to_db_time(value: datetime) -> datetime:
        """A query time (UTC unless it says otherwise) as stored in the database."""
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value + db_offset

    def from_db_time(value: datetime | None) -> str | None:
        return None if value is None else _iso(value - db_offset)

    def event_json(event: SystemEvent) -> dict[str, Any]:
        match = _TAG.match(event.syslog_tag or "")
        program, pid = match["program"] or None, match["pid"]
        message = (event.message or "").removeprefix(" ")  # rsyslog keeps a leading space
        kind = classify(message, program)
        return {
            "id": event.id,
            "date": from_db_time(event.reported_at),
            "received_timestamp": from_db_time(event.received_at),
            "facility": _name(FACILITY_NAMES, event.facility),
            "severity": _name(SEVERITY_NAMES, event.severity),
            "host": event.host,
            "syslog_tag": program,
            "process_id": pid,
            "message_type": kind.message_type,
            "category": kind.category,
            "subcategory": kind.subcategory,
            "component": kind.component,
            "event_name": kind.event_name,
            "message": message,
        }

    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return {"success": True, "data": {"status": "ok", "time": _iso(now)}}

    @app.get("/api/v1/logs")
    def list_logs(
        request: Request,
        session: SessionDep,
        from_: Annotated[datetime | None, Query(alias="from")] = None,
        to: datetime | None = None,
        host: str | None = None,
        facility: FacilityName | None = None,
        severity: SeverityName | None = None,
        syslog_tag: Annotated[str | None, Query(min_length=1, max_length=60)] = None,
        process_id: Annotated[str | None, Query(min_length=1, max_length=32)] = None,
        search: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=500)] = 50,
        order: Literal["asc", "desc"] = "desc",
    ) -> dict[str, Any]:
        unsupported = [name for name in _UNSUPPORTED_FILTERS if name in request.query_params]
        if unsupported:
            raise HTTPException(status_code=400, detail=f"unsupported filter: {', '.join(unsupported)}")

        conditions = []
        if from_ is not None:
            conditions.append(SystemEvent.reported_at >= to_db_time(from_))
        if to is not None:
            conditions.append(SystemEvent.reported_at <= to_db_time(to))
        if host is not None:
            conditions.append(SystemEvent.host == host)
        if facility is not None:
            conditions.append(SystemEvent.facility == FACILITY_NAMES.index(facility))
        if severity is not None:
            conditions.append(SystemEvent.severity == SEVERITY_NAMES.index(severity))
        if syslog_tag is not None:
            # Stored as "name", "name:" or "name[pid]:".
            conditions.append(or_(
                SystemEvent.syslog_tag.in_([syslog_tag, f"{syslog_tag}:"]),
                SystemEvent.syslog_tag.startswith(f"{syslog_tag}[", autoescape=True),
            ))
        if process_id is not None:
            conditions.append(SystemEvent.syslog_tag.contains(f"[{process_id}]", autoescape=True))
        if search:
            conditions.append(SystemEvent.message.contains(search, autoescape=True))

        total = session.scalar(select(func.count()).select_from(SystemEvent).where(*conditions)) or 0
        columns = (SystemEvent.reported_at, SystemEvent.id)
        rows = session.scalars(
            select(SystemEvent)
            .where(*conditions)
            .order_by(*(c.asc() if order == "asc" else c.desc() for c in columns))
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return {
            "success": True,
            "data": {
                "items": [event_json(row) for row in rows],
                "pagination": {
                    "page": page,
                    "page_size": page_size,
                    "total_items": total,
                    "total_pages": (total + page_size - 1) // page_size,
                },
            },
        }

    return app


def create_default_app() -> FastAPI:
    """Factory for `uvicorn logmon.api:create_default_app --factory`."""
    settings = get_settings()
    return create_app(make_session_factory(make_engine(settings.database_url)), settings.db_offset)
