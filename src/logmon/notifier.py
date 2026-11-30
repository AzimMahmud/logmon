"""Email worker: delivers pending notifications from the outbox over SMTP.

Without SMTP configuration nothing is sent and the rows stay 'pending', so no alert is
silently marked as delivered."""

from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from logmon.config import Settings
from logmon.db import NotificationOutbox, utcnow

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 5


def deliver_pending(
    session_factory: sessionmaker[Session],
    settings: Settings,
    smtp_factory=smtplib.SMTP,
    batch_size: int = 50,
) -> dict[str, int]:
    if not settings.smtp_host:
        log.warning("SMTP is not configured (LOGMON_SMTP_HOST); notifications stay pending")
        return {"sent": 0, "failed": 0, "skipped": 1}
    recipients = settings.recipients
    if not recipients:
        log.warning("no alert recipients configured (LOGMON_ALERT_RECIPIENTS)")
        return {"sent": 0, "failed": 0, "skipped": 1}

    counts = {"sent": 0, "failed": 0, "skipped": 0}
    with session_factory() as session:
        pending = session.scalars(
            select(NotificationOutbox)
            .where(NotificationOutbox.status == "pending")
            .order_by(NotificationOutbox.id)
            .limit(batch_size)
        ).all()
        if not pending:
            return counts

        try:
            server = smtp_factory(settings.smtp_host, settings.smtp_port, timeout=30)
        except OSError as exc:
            return _record_connection_failure(session, pending, exc, counts)

        try:
            if settings.smtp_starttls:
                server.starttls()
            if settings.smtp_username:
                server.login(settings.smtp_username, settings.smtp_password or "")
            for item in pending:
                message = EmailMessage()
                message["Subject"] = item.subject
                message["From"] = settings.smtp_sender
                message["To"] = ", ".join(recipients)
                message.set_content(item.body)
                try:
                    server.send_message(message)
                except (smtplib.SMTPException, OSError) as exc:
                    _mark_failure(item, exc)
                    counts["failed"] += 1
                else:
                    item.status = "sent"
                    item.sent_at = utcnow()
                    item.attempts += 1
                    counts["sent"] += 1
        except (smtplib.SMTPException, OSError) as exc:
            _record_connection_failure(session, pending, exc, counts)
        finally:
            try:
                server.quit()
            except (smtplib.SMTPException, OSError):
                pass
        session.commit()
    return counts


def _mark_failure(item: NotificationOutbox, exc: Exception) -> None:
    item.attempts += 1
    item.last_error = str(exc)[:2000]
    if item.attempts >= MAX_ATTEMPTS:
        item.status = "failed"


def _record_connection_failure(session, pending, exc, counts) -> dict[str, int]:
    for item in pending:
        if item.status != "pending":  # already delivered earlier in this batch
            continue
        _mark_failure(item, exc)
        counts["failed"] += 1
    session.commit()
    log.error("SMTP delivery failed: %s", exc)
    return counts
