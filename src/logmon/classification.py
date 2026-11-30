"""Rule-based classification of log messages into categories, components and event names.

Rules are checked in order and the first match wins. Unmatched messages are kept as
"unclassified" rather than dropped."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Classification:
    category: str
    subcategory: str
    component: str | None
    event_name: str
    message_type: str


@dataclass(frozen=True)
class _Rule:
    pattern: re.Pattern[str]
    result: Classification
    tag: re.Pattern[str] | None = None
    component_from_group: bool = False


def _rule(
    pattern: str,
    category: str,
    subcategory: str,
    event_name: str,
    message_type: str,
    component: str | None = None,
    tag: str | None = None,
    component_from_group: bool = False,
) -> _Rule:
    return _Rule(
        pattern=re.compile(pattern, re.IGNORECASE),
        result=Classification(category, subcategory, component, event_name, message_type),
        tag=re.compile(tag, re.IGNORECASE) if tag else None,
        component_from_group=component_from_group,
    )


_RULES: tuple[_Rule, ...] = (
    # Security
    _rule(r"Failed (password|publickey) for|authentication failure|Invalid user",
          "security", "authentication", "ssh_auth_failure", "security_event", "sshd", tag=r"^sshd$"),
    _rule(r"^new user: name=", "security", "account_management", "user_created", "account_event", "useradd"),
    _rule(r"^new group: name=", "security", "account_management", "group_created", "account_event", "groupadd"),
    # Linux systemd
    _rule(r"^Started (?P<svc>.+?)\.?$", "infrastructure", "linux_systemd", "service_started",
          "service_event", component_from_group=True),
    _rule(r"^Stopped (?P<svc>.+?)\.?$", "infrastructure", "linux_systemd", "service_stopped",
          "service_event", component_from_group=True),
    _rule(r"^(?P<svc>[\w.@-]+)\.service: (Failed|Main process exited)", "infrastructure", "linux_systemd",
          "service_failed", "service_event", component_from_group=True),
    _rule(r"man-db-cache-update", "infrastructure", "linux_systemd", "service_run", "service_event",
          "man-db"),
    _rule(r"rc\.local is not marked executable", "infrastructure", "linux_system", "config_warning",
          "system_warning", "rc.local"),
    _rule(r"No space left on device", "infrastructure", "linux_storage", "disk_full", "system_error"),
    _rule(r".*", "infrastructure", "linux_kernel", "kernel_message", "system_message", "kernel",
          tag=r"^kernel$"),
    # Load balancing / VIP
    _rule(r"MASTER|BACKUP|FAULT", "infrastructure", "keepalived", "vip_transition", "failover_event",
          "keepalived", tag=r"keepalived"),
    _rule(r".*", "infrastructure", "keepalived", "keepalived_activity", "failover_event", "keepalived",
          tag=r"keepalived"),
    _rule(r".*", "infrastructure", "haproxy", "haproxy_activity", "load_balancer_event", "haproxy",
          tag=r"^haproxy"),
    _rule(r"\bhaproxy\b", "infrastructure", "haproxy", "haproxy_activity", "load_balancer_event", "haproxy"),
    # Database
    _rule(r"wsrep|galera", "database", "galera", "galera_event", "database_event", "galera"),
    _rule(r".*", "database", "mariadb", "database_event", "database_event", "mariadb",
          tag=r"^(mysqld|mariadb)"),
    # Mail
    _rule(r".*", "mail", "postfix", "mail_service_event", "mail_event", "postfix", tag=r"^postfix"),
    # Application
    _rule(r"System\.\w+Exception|Unhandled exception", "application", "dotnet", "application_exception",
          "application_event"),
    _rule(r"Traceback \(most recent call last\)|\b\w+(Error|Exception): ", "application", "python",
          "application_exception", "application_event"),
    # Custom
    _rule(r"^Hello from (?P<host>\S+)", "custom", "custom_application", "heartbeat", "custom_message",
          "custom"),
)

UNCLASSIFIED = Classification("unclassified", "unknown", None, "unknown", "other")

_VOLATILE = re.compile(r"0x[0-9a-f]+|\d+", re.IGNORECASE)


def classify(message: str, syslog_tag: str | None) -> Classification:
    for rule in _RULES:
        if rule.tag is not None and (syslog_tag is None or not rule.tag.search(syslog_tag)):
            continue
        match = rule.pattern.search(message)
        if not match:
            continue
        result = rule.result
        if rule.component_from_group:
            result = Classification(
                result.category,
                result.subcategory,
                _component_from_name(match.group("svc")),
                result.event_name,
                result.message_type,
            )
        return result
    return UNCLASSIFIED


def _component_from_name(name: str) -> str | None:
    """'Postfix Mail Transport Agent' -> 'postfix'."""
    words = name.split()
    if not words:
        return None
    component = re.sub(r"[^a-z0-9_.@-]", "", words[0].lower())
    return component or None


def fingerprint(message: str) -> str:
    """Stable group key: numbers and hex values are masked so recurring errors group together."""
    normalized = _VOLATILE.sub("#", message.strip().lower())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()
