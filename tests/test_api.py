"""Log query API tests against a temporary SQLite copy of the SystemEvents columns."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from logmon.api import create_app
from logmon.config import Settings
from logmon.db import SystemEvent


@pytest.fixture
def client(session_factory) -> TestClient:
    rows = [
        (11, 0, "db01", 3, 3, "mysqld[7]:", " wsrep: synced with cluster"),
        (11, 5, "db01", 3, 4, "mysqld[71]:", " connection refused by backend"),
        (11, 10, "lb01", 4, 6, "sshd:", " 100% done"),
        (11, 15, "lb01", 3, 6, "sshd-extra:", " other"),
    ]
    with session_factory() as session:
        for hour, minute, host, facility, severity, tag, message in rows:
            when = datetime(2026, 11, 30, hour, minute)
            session.add(SystemEvent(received_at=when, reported_at=when, host=host, facility=facility,
                                    severity=severity, syslog_tag=tag, message=message))
        session.commit()
    return TestClient(create_app(session_factory, timedelta(hours=6)))


def _messages(client, **params):
    response = client.get("/api/v1/logs", params=params)
    assert response.status_code == 200, response.text
    return [item["message"] for item in response.json()["data"]["items"]]


def test_row_is_translated_and_time_converted_to_utc(client):
    item = client.get("/api/v1/logs", params={"order": "asc"}).json()["data"]["items"][0]
    assert item["date"] == "2026-11-30T05:00:00Z"
    assert (item["facility"], item["severity"]) == ("daemon", "err")
    assert (item["syslog_tag"], item["process_id"]) == ("mysqld", "7")
    assert item["message"] == "wsrep: synced with cluster"
    assert item["subcategory"] == "galera"


def test_pagination_newest_first(client):
    data = client.get("/api/v1/logs", params={"page_size": 3}).json()["data"]
    assert data["pagination"]["total_items"] == 4
    assert data["pagination"]["total_pages"] == 2
    assert data["items"][0]["message"] == "other"


def test_filters(client):
    assert len(_messages(client, host="db01")) == 2
    assert _messages(client, severity="warning") == ["connection refused by backend"]
    assert _messages(client, facility="auth") == ["100% done"]
    assert _messages(client, syslog_tag="sshd") == ["100% done"]
    assert _messages(client, process_id="7") == ["wsrep: synced with cluster"]
    assert _messages(client, search="100%") == ["100% done"]


def test_time_range_is_read_as_utc(client):
    assert _messages(client, **{"from": "2026-11-30T05:15:00Z"}) == ["other"]
    assert _messages(client, to="2026-11-30T11:00:00+06:00") == ["wsrep: synced with cluster"]


def test_bad_or_removed_filters_are_rejected(client):
    assert client.get("/api/v1/logs", params={"severity": "loud"}).status_code == 422
    assert client.get("/api/v1/logs", params={"category": "database"}).status_code == 400


def test_offset_setting():
    assert Settings(db_utc_offset="-05:30").db_offset == -timedelta(hours=5, minutes=30)
    with pytest.raises(ValidationError):
        Settings(db_utc_offset="Asia/Dhaka")
