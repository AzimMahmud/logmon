"""REST API for the existing web applications (log viewer, incidents).

Note: no `from __future__ import annotations` here. FastAPI must evaluate the parameter
annotations, and the dependency type alias is defined locally inside create_app."""

from collections.abc import Iterator
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from logmon.config import get_settings
from logmon.db import Incident, LogEvent, make_engine, make_session_factory, utcnow


def _naive_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def _event_json(event: LogEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "date": _iso(event.event_timestamp),
        "received_timestamp": _iso(event.received_timestamp),
        "facility": event.facility,
        "severity": event.severity,
        "host": event.host,
        "syslog_tag": event.syslog_tag,
        "process_id": event.process_id,
        "message_type": event.message_type,
        "category": event.category,
        "subcategory": event.subcategory,
        "component": event.component,
        "event_name": event.event_name,
        "message": event.message,
    }


def _incident_json(incident: Incident) -> dict[str, Any]:
    return {
        "id": incident.id,
        "rule_id": incident.rule_id,
        "severity": incident.severity,
        "status": incident.status,
        "title": incident.title,
        "host": incident.host,
        "component": incident.component,
        "first_seen": _iso(incident.first_seen),
        "last_seen": _iso(incident.last_seen),
        "occurrences": incident.occurrences,
        "sample_message": incident.sample_message,
        "resolved_at": _iso(incident.resolved_at),
    }


def create_app(session_factory: sessionmaker[Session]) -> FastAPI:
    app = FastAPI(title="Centralized Log Monitoring API", version="0.1.0")

    def get_session() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    SessionDep = Annotated[Session, Depends(get_session)]

    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        return {"success": True, "data": {"status": "ok", "time": _iso(utcnow())}}

    @app.get("/api/v1/logs")
    def list_logs(
        session: SessionDep,
        from_: Annotated[datetime | None, Query(alias="from")] = None,
        to: datetime | None = None,
        host: str | None = None,
        facility: str | None = None,
        severity: str | None = None,
        syslog_tag: str | None = None,
        process_id: str | None = None,
        message_type: str | None = None,
        category: str | None = None,
        subcategory: str | None = None,
        search: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=500)] = 50,
        order: Literal["asc", "desc"] = "desc",
    ) -> dict[str, Any]:
        conditions = []
        start, end = _naive_utc(from_), _naive_utc(to)
        if start is not None:
            conditions.append(LogEvent.event_timestamp >= start)
        if end is not None:
            conditions.append(LogEvent.event_timestamp <= end)
        for column, value in (
            (LogEvent.host, host),
            (LogEvent.facility, facility),
            (LogEvent.severity, severity),
            (LogEvent.syslog_tag, syslog_tag),
            (LogEvent.process_id, process_id),
            (LogEvent.message_type, message_type),
            (LogEvent.category, category),
            (LogEvent.subcategory, subcategory),
        ):
            if value is not None:
                conditions.append(column == value)
        if search:
            conditions.append(LogEvent.message.contains(search, autoescape=True))

        total = session.scalar(select(func.count()).select_from(LogEvent).where(*conditions)) or 0
        order_by = LogEvent.event_timestamp.asc() if order == "asc" else LogEvent.event_timestamp.desc()
        rows = session.scalars(
            select(LogEvent)
            .where(*conditions)
            .order_by(order_by, LogEvent.received_timestamp.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return {
            "success": True,
            "data": {
                "items": [_event_json(row) for row in rows],
                "pagination": {
                    "page": page,
                    "page_size": page_size,
                    "total_items": total,
                    "total_pages": (total + page_size - 1) // page_size,
                },
            },
        }

    @app.get("/api/v1/incidents")
    def list_incidents(
        session: SessionDep,
        status: Literal["open", "resolved"] | None = "open",
        severity: Literal["critical", "warning"] | None = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> dict[str, Any]:
        query = select(Incident).order_by(Incident.last_seen.desc()).limit(limit)
        if status:
            query = query.where(Incident.status == status)
        if severity:
            query = query.where(Incident.severity == severity)
        return {"success": True, "data": {"items": [_incident_json(i) for i in session.scalars(query)]}}

    @app.post("/api/v1/incidents/{incident_id}/resolve")
    def resolve_incident(incident_id: int, session: SessionDep) -> dict[str, Any]:
        incident = session.get(Incident, incident_id)
        if incident is None:
            raise HTTPException(status_code=404, detail="incident not found")
        incident.status = "resolved"
        incident.resolved_at = utcnow()
        session.commit()
        return {"success": True, "data": _incident_json(incident)}

    return app


def create_default_app() -> FastAPI:
    """Factory for `uvicorn logmon.api:create_default_app --factory`."""
    settings = get_settings()
    return create_app(make_session_factory(make_engine(settings.database_url)))
