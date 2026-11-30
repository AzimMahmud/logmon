"""Syslog parsing and normalization.

Handles RFC 5424, RFC 3164 (BSD) and bare "tag: message" lines. Anything else is kept as
a raw record: the original text is always preserved and missing fields stay None."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

FACILITY_NAMES = (
    "kern", "user", "mail", "daemon", "auth", "syslog", "lpr", "news",
    "uucp", "cron", "authpriv", "ftp", "ntp", "security", "console", "solaris-cron",
    "local0", "local1", "local2", "local3", "local4", "local5", "local6", "local7",
)
SEVERITY_NAMES = ("emerg", "alert", "crit", "err", "warning", "notice", "info", "debug")

_PRI = re.compile(r"^<(\d{1,3})>")
_RFC5424 = re.compile(
    r"^(?P<version>[1-9]\d{0,2}) (?P<ts>\S+) (?P<host>\S+) (?P<app>\S+) (?P<procid>\S+) "
    r"(?P<msgid>\S+) (?P<sd>-|(?:\[(?:\\.|[^\]\\])*\])+)(?: (?P<msg>.*))?$",
    re.DOTALL,
)
_RFC3164 = re.compile(
    r"^(?P<ts>[A-Z][a-z]{2} +\d{1,2} \d{2}:\d{2}:\d{2}) (?P<host>\S+) "
    r"(?P<tag>[^\s:\[]+)(?:\[(?P<pid>[^\]]*)\])?:? ?(?P<msg>.*)$",
    re.DOTALL,
)
_TAGGED = re.compile(r"^(?P<tag>[^\s:\[]+)(?:\[(?P<pid>[^\]]*)\])?: (?P<msg>.*)$", re.DOTALL)


@dataclass(frozen=True)
class ParsedRecord:
    message_format: str  # rfc5424 | rfc3164 | tagged | raw
    event_timestamp: datetime | None  # naive UTC
    facility: str | None
    severity_code: int | None
    severity: str | None
    hostname: str | None
    syslog_tag: str | None
    process_id: str | None
    message: str
    raw: str


def _nil(value: str | None) -> str | None:
    return None if value in (None, "", "-") else value


def _to_utc_naive(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.astimezone()  # naive timestamps are interpreted in the collector's local time
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _parse_5424_timestamp(value: str) -> datetime | None:
    if value == "-":
        return None
    return _to_utc_naive(datetime.fromisoformat(value))  # raises ValueError when invalid


def _parse_3164_timestamp(value: str, received_at: datetime) -> datetime:
    """RFC 3164 has no year. Use the receive year, rolling back if that would be in the future."""
    normalized = " ".join(value.split())
    year = received_at.astimezone().year
    local = datetime.strptime(f"{year} {normalized}", "%Y %b %d %H:%M:%S").astimezone()
    if local > received_at.astimezone() + timedelta(days=1):
        local = local.replace(year=year - 1)
    return _to_utc_naive(local)


def _decode_pri(pri: int | None) -> tuple[str | None, int | None, str | None]:
    if pri is None:
        return None, None, None
    facility, severity = divmod(pri, 8)
    return FACILITY_NAMES[facility], severity, SEVERITY_NAMES[severity]


def parse_line(line: str, received_at: datetime, default_host: str | None = None) -> ParsedRecord:
    """Parse one line. received_at must be timezone-aware (UTC)."""
    raw = line.rstrip("\r\n")
    text = raw
    pri: int | None = None
    match = _PRI.match(text)
    if match and int(match.group(1)) <= 191:
        pri = int(match.group(1))
        text = text[match.end():]
    facility, severity_code, severity = _decode_pri(pri)
    common = dict(facility=facility, severity_code=severity_code, severity=severity, raw=raw)

    match = _RFC5424.match(text)
    if match:
        try:
            timestamp = _parse_5424_timestamp(match["ts"])
        except ValueError:
            timestamp = False  # not a valid RFC 5424 header; try the other formats
        if timestamp is not False:
            return ParsedRecord(
                message_format="rfc5424",
                event_timestamp=timestamp,
                hostname=_nil(match["host"]),
                syslog_tag=_nil(match["app"]),
                process_id=_nil(match["procid"]),
                message=(match["msg"] or "").lstrip("\ufeff"),
                **common,
            )

    match = _RFC3164.match(text)
    if match:
        return ParsedRecord(
            message_format="rfc3164",
            event_timestamp=_parse_3164_timestamp(match["ts"], received_at),
            hostname=match["host"],
            syslog_tag=match["tag"],
            process_id=_nil(match["pid"]),
            message=match["msg"],
            **common,
        )

    match = _TAGGED.match(text)
    if match:
        return ParsedRecord(
            message_format="tagged",
            event_timestamp=None,
            hostname=default_host,
            syslog_tag=match["tag"],
            process_id=_nil(match["pid"]),
            message=match["msg"],
            **common,
        )

    return ParsedRecord(
        message_format="raw",
        event_timestamp=None,
        hostname=default_host,
        syslog_tag=None,
        process_id=None,
        message=text,
        **common,
    )
