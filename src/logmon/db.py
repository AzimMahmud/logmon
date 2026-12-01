"""Read-only access to the table that rsyslog (ommysql) writes.

logmon never creates or changes tables. Only the columns it reads are mapped."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Engine, Integer, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker


class Base(DeclarativeBase):
    pass


class SystemEvent(Base):
    __tablename__ = "SystemEvents"

    id: Mapped[int] = mapped_column("ID", Integer, primary_key=True)
    received_at: Mapped[datetime | None] = mapped_column("ReceivedAt", DateTime)
    reported_at: Mapped[datetime | None] = mapped_column("DeviceReportedTime", DateTime)
    facility: Mapped[int | None] = mapped_column("Facility", Integer)
    severity: Mapped[int | None] = mapped_column("Priority", Integer)  # syslog severity 0-7
    host: Mapped[str | None] = mapped_column("FromHost", String(60))
    message: Mapped[str | None] = mapped_column("Message", Text)
    syslog_tag: Mapped[str | None] = mapped_column("SysLogTag", String(60))  # e.g. "sshd[88]:"


def make_engine(url: str) -> Engine:
    kwargs: dict = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **kwargs)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)
