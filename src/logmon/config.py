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


def get_settings() -> Settings:
    return Settings()
