"""Runtime configuration. Every setting can be overridden with a LOGMON_ environment variable."""

from __future__ import annotations

import re
from datetime import timedelta

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_OFFSET = re.compile(r"^([+-])(\d{2}):([0-5]\d)$")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LOGMON_", env_file=".env", extra="ignore")

    # The database that rsyslog writes to, e.g.
    # mysql+pymysql://user:password@127.0.0.1:3306/Syslog?charset=utf8mb4
    database_url: str = "sqlite:///./logmon.db"

    # UTC offset of the times stored in SystemEvents. rsyslog stores local time by default.
    db_utc_offset: str = "+00:00"

    @field_validator("db_utc_offset")
    @classmethod
    def _check_offset(cls, value: str) -> str:
        if not _OFFSET.match(value):
            raise ValueError("use the form +06:00 or -05:30")
        return value

    @property
    def db_offset(self) -> timedelta:
        sign, hours, minutes = _OFFSET.match(self.db_utc_offset).groups()
        offset = timedelta(hours=int(hours), minutes=int(minutes))
        return -offset if sign == "-" else offset


def get_settings() -> Settings:
    return Settings()
