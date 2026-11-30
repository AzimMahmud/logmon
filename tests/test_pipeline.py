"""Collector, rule engine, notifier and API tests (end to end on a temporary SQLite database)."""

from __future__ import annotations

import os
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from logmon.api import create_app
from logmon.collector import FileCollector
from logmon.db import Incident, LogEvent, NotificationOutbox, ReceiverCheckpoint
from logmon.notifier import deliver_pending
from logmon.rules import RuleEngine


def _collector(session_factory, settings, pattern):
    return FileCollector(session_factory, pattern, hooks=[RuleEngine(settings)])


def _write(path, lines, mode="a"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, mode, encoding="utf-8", newline="\n") as handle:
        handle.write("".join(line + "\n" for line in lines))


def test_collector_reads_each_line_once_and_resumes(tmp_path, session_factory, settings):
    log = tmp_path / "remote" / "lb01" / "haproxy.log"
    _write(log, ["<30>Nov 30 11:00:00 lb01 haproxy[9]: first"], mode="w")
    collector = _collector(session_factory, settings, str(tmp_path / "remote" / "*" / "*.log"))

    assert collector.collect_once() == 1
    assert collector.collect_once() == 0  # nothing new, nothing duplicated

    _write(log, ["<30>Nov 30 11:01:00 lb01 haproxy[9]: second"])
    assert collector.collect_once() == 1

    with session_factory() as session:
        messages = session.scalars(select(LogEvent.message).order_by(LogEvent.message)).all()
    assert messages == ["first", "second"]


def test_partial_line_waits_for_newline(tmp_path, session_factory, settings):
    log = tmp_path / "remote" / "db01" / "mysqld.log"
    log.parent.mkdir(parents=True)
    log.write_bytes(b"<27>Nov 30 11:00:00 db01 mysqld: complete\n<27>Nov 30 11:00:01 db01 mysqld: half")
    collector = _collector(session_factory, settings, str(tmp_path / "remote" / "*" / "*.log"))

    assert collector.collect_once() == 1
    with log.open("ab") as handle:
        handle.write(b" done\n")
    assert collector.collect_once() == 1

    with session_factory() as session:
        messages = session.scalars(select(LogEvent.message).order_by(LogEvent.id)).all()
    assert sorted(messages) == ["complete", "half done"]


def test_rotation_restarts_from_beginning(tmp_path, session_factory, settings):
    log = tmp_path / "remote" / "lb02" / "keepalived.log"
    _write(log, ["<30>Nov 30 10:00:00 lb02 Keepalived[1]: old line one"], mode="w")
    collector = _collector(session_factory, settings, str(tmp_path / "remote" / "*" / "*.log"))
    collector.collect_once()

    # Simulate logrotate: the file is replaced with a shorter, new one.
    os.remove(log)
    _write(log, ["<30>Nov 30 10:05:00 lb02 Keepalived[1]: new"], mode="w")
    assert collector.collect_once() == 1

    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(LogEvent)) == 2


def test_error_and_service_events_open_incident_once(tmp_path, session_factory, settings):
    log = tmp_path / "remote" / "lb01" / "systemd.log"
    _write(log, [
        "<30>Nov 30 11:00:00 lb01 systemd[1]: Stopped HAProxy Load Balancer.",
        "<30>Nov 30 11:01:00 lb01 systemd[1]: Stopped HAProxy Load Balancer.",
        "<30>Nov 30 11:02:00 lb01 useradd[5]: new user: name=intruder, UID=1001",
    ], mode="w")
    collector = _collector(session_factory, settings, str(tmp_path / "remote" / "*" / "*.log"))
    collector.collect_once()

    with session_factory() as session:
        incidents = session.scalars(select(Incident).order_by(Incident.rule_id)).all()
        rule_ids = [i.rule_id for i in incidents]
        assert "critical_service_stopped" in rule_ids
        assert "unexpected_user_created" in rule_ids
        stopped = next(i for i in incidents if i.rule_id == "critical_service_stopped")
        assert stopped.severity == "critical"
        assert stopped.occurrences == 2
        assert session.scalar(select(func.count()).select_from(NotificationOutbox)) == len(incidents)


def test_ssh_bruteforce_threshold(tmp_path, session_factory, settings):
    log = tmp_path / "remote" / "lb01" / "sshd.log"
    _write(log, [
        f"<38>Nov 30 11:0{i}:00 lb01 sshd[{100 + i}]: Failed password for root from 10.0.0.9"
        for i in range(4)
    ], mode="w")
    _collector(session_factory, settings, str(tmp_path / "remote" / "*" / "*.log")).collect_once()

    with session_factory() as session:
        rule_ids = session.scalars(select(Incident.rule_id)).all()
    assert "ssh_bruteforce" in rule_ids  # threshold is 3 in the test settings


def test_notifier_without_smtp_keeps_messages_pending(session_factory, settings):
    with session_factory() as session:
        session.add(NotificationOutbox(subject="s", body="b"))
        session.commit()
    result = deliver_pending(session_factory, settings)
    assert result["sent"] == 0
    with session_factory() as session:
        assert session.scalar(select(NotificationOutbox.status)) == "pending"


def test_notifier_sends_and_marks_sent(session_factory, settings):
    settings.smtp_host = "smtp.example.com"
    settings.smtp_starttls = False
    sent: list = []

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            self.host = host

        def send_message(self, message):
            sent.append(message)

        def quit(self):
            pass

    with session_factory() as session:
        session.add(NotificationOutbox(subject="[CRITICAL] down", body="details"))
        session.commit()
    result = deliver_pending(session_factory, settings, smtp_factory=FakeSMTP)
    assert result == {"sent": 1, "failed": 0, "skipped": 0}
    assert sent[0]["Subject"] == "[CRITICAL] down"
    assert sent[0]["To"] == "admin@example.com"
    with session_factory() as session:
        assert session.scalar(select(NotificationOutbox.status)) == "sent"


def test_api_log_filters_and_pagination(tmp_path, session_factory, settings):
    log = tmp_path / "remote" / "db01" / "mysqld.log"
    _write(log, [
        "<27>Nov 30 11:00:00 db01 mysqld[7]: wsrep: synced with cluster",
        "<27>Nov 30 11:05:00 db01 mysqld[7]: connection refused by backend",
        "<30>Nov 30 11:10:00 db01 systemd[1]: Started MariaDB database server.",
    ], mode="w")
    _collector(session_factory, settings, str(tmp_path / "remote" / "*" / "*.log")).collect_once()
    client = TestClient(create_app(session_factory))

    body = client.get("/api/v1/logs", params={"host": "db01", "page_size": 2}).json()
    assert body["success"] is True
    assert body["data"]["pagination"]["total_items"] == 3
    assert body["data"]["pagination"]["total_pages"] == 2
    assert len(body["data"]["items"]) == 2

    search = client.get("/api/v1/logs", params={"search": "refused"}).json()["data"]["items"]
    assert len(search) == 1 and search[0]["message"] == "connection refused by backend"

    galera = client.get("/api/v1/logs", params={"category": "database", "subcategory": "galera"}).json()
    assert galera["data"]["pagination"]["total_items"] == 1
    assert galera["data"]["items"][0]["date"].endswith("Z")

    assert client.get("/api/v1/logs", params={"from": "2030-01-01T00:00:00Z"}).json()[
        "data"]["pagination"]["total_items"] == 0


def test_api_incident_resolve(tmp_path, session_factory, settings):
    with session_factory() as session:
        session.add(Incident(dedupe_key="k", rule_id="r", severity="critical", title="t",
                             sample_message="m"))
        session.commit()
    client = TestClient(create_app(session_factory))

    open_items = client.get("/api/v1/incidents").json()["data"]["items"]
    assert len(open_items) == 1
    incident_id = open_items[0]["id"]
    resolved = client.post(f"/api/v1/incidents/{incident_id}/resolve").json()["data"]
    assert resolved["status"] == "resolved"
    assert client.get("/api/v1/incidents").json()["data"]["items"] == []
    assert client.post("/api/v1/incidents/999/resolve").status_code == 404


def test_checkpoint_is_stored_per_file(tmp_path, session_factory, settings):
    log = tmp_path / "remote" / "lb01" / "x.log"
    _write(log, ["<30>Nov 30 11:00:00 lb01 app: hi"], mode="w")
    _collector(session_factory, settings, str(tmp_path / "remote" / "*" / "*.log")).collect_once()
    with session_factory() as session:
        checkpoint = session.get(ReceiverCheckpoint, str(log))
        assert checkpoint.offset == log.stat().st_size


def test_settings_recipients_parsing():
    s = SimpleNamespace(alert_recipients=" a@x.org, ,b@x.org ")
    from logmon.config import Settings
    assert Settings.recipients.fget(s) == ["a@x.org", "b@x.org"]
