from logmon.classification import classify, fingerprint


def test_systemd_start_extracts_component():
    result = classify("Started Postfix Mail Transport Agent.", "systemd")
    assert (result.category, result.subcategory) == ("infrastructure", "linux_systemd")
    assert result.event_name == "service_started"
    assert result.component == "postfix"


def test_new_user_is_account_management():
    result = classify("new user: name=postfix, UID=110, GID=117", "useradd")
    assert result.subcategory == "account_management"
    assert result.event_name == "user_created"


def test_rc_local_warning():
    result = classify("/etc/rc.local is not marked executable", "systemd")
    assert result.event_name == "config_warning"


def test_ssh_failure_needs_sshd_tag():
    assert classify("Failed password for root from 10.0.0.5", "sshd").event_name == "ssh_auth_failure"
    assert classify("Failed password for root from 10.0.0.5", "other").event_name != "ssh_auth_failure"


def test_haproxy_by_tag():
    result = classify("backend web_pool has no server available", "haproxy")
    assert (result.category, result.component) == ("infrastructure", "haproxy")


def test_galera_event():
    result = classify("wsrep: Node is not in Primary component", "mysqld")
    assert result.category == "database"
    assert result.subcategory == "galera"


def test_dotnet_and_python_exceptions():
    assert classify("System.NullReferenceException: object reference", "app").subcategory == "dotnet"
    assert classify("Traceback (most recent call last):", "app").subcategory == "python"


def test_unmatched_message_is_unclassified_not_dropped():
    result = classify("something nobody has a rule for", None)
    assert result.category == "unclassified"


def test_fingerprint_groups_numbers_together():
    assert fingerprint("timeout after 1200 ms") == fingerprint("timeout after 980 ms")
    assert fingerprint("timeout after 1200 ms") != fingerprint("connection refused")
