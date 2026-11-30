"""Analysis and incident engine.

Each rule turns log events into findings. A finding opens an incident, or increments the
occurrence count of the open incident with the same dedupe key. Only newly opened incidents
queue an email, so a flapping service does not flood the administrators."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from logmon.config import Settings
from logmon.db import Incident, LogEvent, NotificationOutbox, utcnow

CRITICAL_SERVICES = {"haproxy", "keepalived", "mariadb", "mysqld", "galera"}
GALERA_UNHEALTHY = re.compile(r"non-Primary|not ready|desync|Node is not", re.IGNORECASE)


@dataclass(frozen=True)
class Finding:
    rule_id: str
    severity: str  # critical | warning
    title: str
    dedupe_key: str
    host: str | None
    component: str | None
    sample_message: str
    seen_at: datetime | None = None  # naive UTC time of the triggering event


class RuleEngine:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def __call__(self, session: Session, events: list[LogEvent]) -> None:
        self.process(session, events)

    def process(self, session: Session, events: list[LogEvent]) -> list[Incident]:
        if not events:
            return []
        session.flush()  # make the new events visible to the threshold queries below
        findings: list[Finding] = []
        for event in events:
            findings.extend(self._event_findings(event))
        findings.extend(self._ssh_bruteforce(session, events))

        opened: list[Incident] = []
        for finding in findings:
            incident, created = self._upsert(session, finding)
            if created:
                opened.append(incident)
        return opened

    # -- single-event rules ------------------------------------------------
    def _event_findings(self, event: LogEvent) -> list[Finding]:
        found: list[Finding] = []
        host, component, message = event.host, event.component, event.message
        seen = event.event_timestamp or event.received_timestamp

        def add(rule_id: str, severity: str, title: str) -> None:
            found.append(Finding(
                rule_id=rule_id,
                severity=severity,
                title=title,
                dedupe_key=f"{rule_id}|{host or '-'}|{component or '-'}",
                host=host,
                component=component,
                sample_message=message,
                seen_at=seen,
            ))

        if event.event_name == "service_stopped" and component in CRITICAL_SERVICES:
            add("critical_service_stopped", "critical", f"{component} stopped on {host}")
        elif event.event_name in ("service_stopped", "service_failed") and component == "postfix":
            add("mail_service_down", "warning", f"Postfix stopped or failed on {host}")
        elif event.event_name == "service_failed" and component in CRITICAL_SERVICES:
            add("critical_service_failed", "critical", f"{component} failed on {host}")
        if event.event_name == "user_created":
            add("unexpected_user_created", "warning", f"New user account on {host}: {message}")
        if event.event_name == "vip_transition":
            add("vip_failover", "warning", f"Keepalived state change on {host}: {message}")
        if event.event_name == "disk_full":
            add("filesystem_full", "critical", f"Disk full on {host}")
        if event.event_name == "galera_event" and GALERA_UNHEALTHY.search(message):
            add("galera_unhealthy", "critical", f"Galera node problem on {host}")
        if event.severity_code is not None and event.severity_code <= 3 and event.category != "custom":
            severity = "critical" if event.severity_code <= 2 else "warning"
            add("error_log", severity, f"{event.severity} log from {event.syslog_tag or 'unknown'} on {host}")
        return found

    # -- threshold rules -----------------------------------------------------
    def _ssh_bruteforce(self, session: Session, events: list[LogEvent]) -> list[Finding]:
        hosts = {e.host for e in events if e.event_name == "ssh_auth_failure"}
        findings: list[Finding] = []
        window = timedelta(minutes=self._settings.ssh_failure_window_minutes)
        for host in hosts:
            newest = session.scalar(
                select(func.max(LogEvent.event_timestamp))
                .where(LogEvent.host == host, LogEvent.event_name == "ssh_auth_failure")
            )
            if newest is None:
                continue
            count = session.scalar(
                select(func.count()).where(
                    LogEvent.host == host,
                    LogEvent.event_name == "ssh_auth_failure",
                    LogEvent.event_timestamp >= newest - window,
                )
            ) or 0
            if count >= self._settings.ssh_failure_threshold:
                findings.append(Finding(
                    rule_id="ssh_bruteforce",
                    severity="warning",
                    title=f"{count} SSH authentication failures on {host} in "
                          f"{self._settings.ssh_failure_window_minutes} min",
                    dedupe_key=f"ssh_bruteforce|{host or '-'}",
                    host=host,
                    component="sshd",
                    sample_message=f"{count} failures; latest at {newest.isoformat()}",
                    seen_at=newest,
                ))
        return findings

    # -- incident persistence ------------------------------------------------
    def _upsert(self, session: Session, finding: Finding) -> tuple[Incident, bool]:
        existing = session.scalar(
            select(Incident).where(
                Incident.dedupe_key == finding.dedupe_key, Incident.status == "open"
            )
        )
        seen = finding.seen_at or utcnow()
        if existing is not None:
            existing.occurrences += 1
            existing.last_seen = max(existing.last_seen, seen)
            return existing, False

        incident = Incident(
            dedupe_key=finding.dedupe_key,
            rule_id=finding.rule_id,
            severity=finding.severity,
            status="open",
            title=finding.title[:255],
            host=finding.host,
            component=finding.component,
            first_seen=seen,
            last_seen=seen,
            occurrences=1,
            sample_message=finding.sample_message,
        )
        session.add(incident)
        session.flush()
        session.add(NotificationOutbox(
            incident_id=incident.id,
            subject=f"[{finding.severity.upper()}] {finding.title}"[:255],
            body=(
                f"Rule: {finding.rule_id}\n"
                f"Host: {finding.host or '-'}\n"
                f"Component: {finding.component or '-'}\n"
                f"Sample: {finding.sample_message}\n"
            ),
        ))
        return incident, True
