from datetime import datetime, timezone

from logmon.classification import classify
from logmon.parsing import parse_line

RECEIVED = datetime(2026, 11, 30, 11, 18, 40, tzinfo=timezone.utc)


def test_rfc3164_with_pri_decodes_facility_and_severity():
    rec = parse_line("<30>Nov 30 11:16:34 lb01 systemd[1]: Started Postfix Mail Transport Agent.",
                     RECEIVED)
    assert rec.message_format == "rfc3164"
    assert rec.facility == "daemon"          # 30 // 8 == 3
    assert rec.severity == "info"            # 30 % 8 == 6
    assert rec.severity_code == 6
    assert rec.hostname == "lb01"
    assert rec.syslog_tag == "systemd"
    assert rec.process_id == "1"
    assert rec.message == "Started Postfix Mail Transport Agent."
    assert rec.event_timestamp is not None


def test_rfc3164_year_rolls_back_when_in_future():
    # A December event received in early January belongs to the previous year.
    received = datetime(2027, 1, 1, 0, 5, tzinfo=timezone.utc)
    rec = parse_line("<13>Dec 31 23:59:00 db01 app: hello", received)
    assert rec.event_timestamp.year == 2026


def test_rfc5424_parses_all_header_fields():
    line = ('<165>1 2026-11-30T11:16:34.123Z db01 mysqld 4242 ID47 '
            '[exampleSDID@32473 iut="3"] Galera node synced')
    rec = parse_line(line, RECEIVED)
    assert rec.message_format == "rfc5424"
    assert rec.event_timestamp == datetime(2026, 11, 30, 11, 16, 34, 123000)
    assert rec.hostname == "db01"
    assert rec.syslog_tag == "mysqld"
    assert rec.process_id == "4242"
    assert rec.message == "Galera node synced"
    assert rec.severity == "notice"


def test_rfc5424_nil_values_become_none():
    rec = parse_line("<13>1 - - - - - - plain message", RECEIVED)
    assert rec.message_format == "rfc5424"
    assert rec.event_timestamp is None
    assert rec.hostname is None and rec.syslog_tag is None and rec.process_id is None
    assert rec.message == "plain message"


def test_tagged_line_without_header_uses_default_host():
    rec = parse_line("sshd[88]: Failed password for root", RECEIVED, default_host="lb02")
    assert rec.message_format == "tagged"
    assert rec.hostname == "lb02"
    assert rec.syslog_tag == "sshd"
    assert rec.process_id == "88"
    assert rec.event_timestamp is None


def test_unstructured_line_is_kept_raw():
    haproxy_line = "192.168.100.1 {_gateway} :64319 [30/Nov/2026:11:18:40.490] haproxy_statistics"
    rec = parse_line(haproxy_line, RECEIVED, default_host="lb01")
    assert rec.message_format == "raw"
    assert rec.message == haproxy_line
    assert rec.raw == haproxy_line
    assert rec.severity is None and rec.facility is None


def test_hello_message_is_raw_with_host_from_path():
    rec = parse_line("Hello from lb01", RECEIVED, default_host="receiver")
    assert rec.message == "Hello from lb01"
    assert rec.hostname == "receiver"
    assert classify(rec.message, rec.syslog_tag).event_name == "heartbeat"
