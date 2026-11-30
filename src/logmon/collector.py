"""File collector for the rsyslog receivers.

Reads complete lines from files matching a glob, parses and classifies them, stores the
events and advances the checkpoint in one transaction. A crash therefore never loses or
duplicates events. Rotation is detected by inode change or by the file shrinking."""

from __future__ import annotations

import glob
import logging
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from logmon.classification import classify, fingerprint
from logmon.db import LogEvent, ReceiverCheckpoint, utcnow
from logmon.parsing import ParsedRecord, parse_line

log = logging.getLogger(__name__)

# Called inside the same transaction as the insert, so incidents commit atomically with events.
EventHook = Callable[[Session, list[LogEvent]], None]


def build_log_event(parsed: ParsedRecord, source_file: str, received_at: datetime) -> LogEvent:
    classification = classify(parsed.message, parsed.syslog_tag)
    return LogEvent(
        event_timestamp=parsed.event_timestamp,
        received_timestamp=received_at,
        host=parsed.hostname,
        source_file=source_file,
        facility=parsed.facility,
        severity=parsed.severity,
        severity_code=parsed.severity_code,
        syslog_tag=parsed.syslog_tag,
        process_id=parsed.process_id,
        message_format=parsed.message_format,
        category=classification.category,
        subcategory=classification.subcategory,
        component=classification.component,
        event_name=classification.event_name,
        message_type=classification.message_type,
        fingerprint=fingerprint(parsed.message),
        message=parsed.message,
        raw=parsed.raw,
    )


class FileCollector:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        pattern: str,
        *,
        batch_size: int = 500,
        max_read_bytes: int = 8 * 1024 * 1024,
        hooks: list[EventHook] | None = None,
    ) -> None:
        self._sessions = session_factory
        self._pattern = pattern
        self._max_read_bytes = max_read_bytes
        self._batch_size = batch_size
        self._hooks = hooks or []

    def collect_once(self) -> int:
        """Process every matching file once. Returns the number of events stored."""
        total = 0
        for name in sorted(glob.glob(self._pattern)):
            try:
                total += self._collect_file(Path(name))
            except OSError as exc:
                log.warning("cannot read %s: %s", name, exc)
        return total

    def _collect_file(self, path: Path) -> int:
        stat = path.stat()
        inode = str(stat.st_ino)
        key = str(path)
        received_at = datetime.now(timezone.utc)

        with self._sessions() as session:
            checkpoint = session.get(ReceiverCheckpoint, key)
            offset = 0
            if checkpoint is not None and checkpoint.inode == inode and checkpoint.offset <= stat.st_size:
                offset = checkpoint.offset
            elif checkpoint is not None:
                log.info("%s was rotated or replaced; reading from the start", key)

            with path.open("rb") as handle:
                handle.seek(offset)
                data = handle.read(self._max_read_bytes)

            # Only complete lines are consumed. A partial last line waits for its newline.
            end = data.rfind(b"\n")
            if end == -1:
                return 0
            chunk = data[: end + 1]

            default_host = path.parent.name or None
            events: list[LogEvent] = []
            for raw_line in chunk.split(b"\n"):
                text = raw_line.decode("utf-8", errors="replace").rstrip("\r")
                if not text.strip():
                    continue
                parsed = parse_line(text, received_at, default_host=default_host)
                events.append(build_log_event(parsed, key, received_at.replace(tzinfo=None)))

            for start in range(0, len(events), self._batch_size):
                session.add_all(events[start : start + self._batch_size])
            session.flush()

            if checkpoint is None:
                checkpoint = ReceiverCheckpoint(path=key, inode=inode, offset=0)
                session.add(checkpoint)
            checkpoint.inode = inode
            checkpoint.offset = offset + len(chunk)
            checkpoint.updated_at = utcnow()

            for hook in self._hooks:
                hook(session, events)
            session.commit()
            return len(events)
