"""SQLAlchemy models and engine helpers.

The same models run on SQLite (development, tests) and MariaDB/MySQL (Galera production)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import BigInteger, DateTime, Engine, Index, Integer, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


def utcnow() -> datetime:
    """Naive UTC timestamp. All timestamps are stored as naive UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class LogEvent(Base):
    __tablename__ = "log_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    event_timestamp: Mapped[datetime | None] = mapped_column(DateTime)
    received_timestamp: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    host: Mapped[str | None] = mapped_column(String(255))
    source_file: Mapped[str | None] = mapped_column(String(1024))

    facility: Mapped[str | None] = mapped_column(String(32))
    severity: Mapped[str | None] = mapped_column(String(16))
    severity_code: Mapped[int | None] = mapped_column(Integer)
    syslog_tag: Mapped[str | None] = mapped_column(String(255))
    process_id: Mapped[str | None] = mapped_column(String(32))
    message_format: Mapped[str] = mapped_column(String(16))

    category: Mapped[str] = mapped_column(String(64))
    subcategory: Mapped[str] = mapped_column(String(64))
    component: Mapped[str | None] = mapped_column(String(64))
    event_name: Mapped[str] = mapped_column(String(64))
    message_type: Mapped[str] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(64))

    message: Mapped[str] = mapped_column(Text)
    raw: Mapped[str] = mapped_column(Text)

    __table_args__ = (
        Index("ix_log_events_host_ts", "host", "event_timestamp"),
        Index("ix_log_events_severity_ts", "severity", "event_timestamp"),
        Index("ix_log_events_category_ts", "category", "event_timestamp"),
        Index("ix_log_events_fingerprint", "fingerprint"),
    )


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    dedupe_key: Mapped[str] = mapped_column(String(255), index=True)
    rule_id: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16))  # critical | warning
    status: Mapped[str] = mapped_column(String(16), default="open")  # open | resolved
    title: Mapped[str] = mapped_column(String(255))
    host: Mapped[str | None] = mapped_column(String(255))
    component: Mapped[str | None] = mapped_column(String(64))
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    occurrences: Mapped[int] = mapped_column(Integer, default=1)
    sample_message: Mapped[str] = mapped_column(Text)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)


class ReceiverCheckpoint(Base):
    """Read position per file. The inode detects rotation; offset is the next byte to read."""

    __tablename__ = "receiver_checkpoints"

    # 512 chars * 4 bytes (utf8mb4) stays under the InnoDB index key limit.
    path: Mapped[str] = mapped_column(String(512), primary_key=True)
    inode: Mapped[str] = mapped_column(String(64))
    offset: Mapped[int] = mapped_column(BigInteger, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class NotificationOutbox(Base):
    __tablename__ = "notification_outbox"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[int | None] = mapped_column(Integer)
    subject: Mapped[str] = mapped_column(String(255))
    body: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | sent | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)


# The database may be an existing one with a non-Unicode default character set.
for _table in Base.metadata.tables.values():
    _table.dialect_options["mysql"]["charset"] = "utf8mb4"


def make_engine(url: str) -> Engine:
    kwargs: dict = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **kwargs)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def init_db(engine: Engine) -> None:
    Base.metadata.create_all(engine)
