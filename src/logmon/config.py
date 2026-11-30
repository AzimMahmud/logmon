"""Runtime configuration. Every setting can be overridden with a LOGMON_ environment variable."""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LOGMON_", env_file=".env", extra="ignore")

    # SQLite by default for development. For the Galera cluster use e.g.
    # mysql+pymysql://user:password@192.168.100.120:3306/logmon
    database_url: str = "sqlite:///./logmon.db"

    # Glob for the files written by rsyslog, e.g. /var/log/remote/*/*.log
    log_glob: str = "./var/remote/*/*.log"
    batch_size: int = 500
    max_read_bytes: int = 8 * 1024 * 1024

    ssh_failure_threshold: int = 5
    ssh_failure_window_minutes: int = 10

    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_sender: str = "logmon@localhost"
    smtp_starttls: bool = True
    # Comma-separated list of administrator addresses.
    alert_recipients: str = ""

    @property
    def recipients(self) -> list[str]:
        return [item.strip() for item in self.alert_recipients.split(",") if item.strip()]


def get_settings() -> Settings:
    return Settings()
