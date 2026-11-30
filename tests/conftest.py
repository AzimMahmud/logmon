from __future__ import annotations

import pytest
from sqlalchemy.orm import sessionmaker

from logmon.config import Settings
from logmon.db import init_db, make_engine, make_session_factory


@pytest.fixture
def session_factory(tmp_path) -> sessionmaker:
    engine = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    init_db(engine)
    yield make_session_factory(engine)
    engine.dispose()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        ssh_failure_threshold=3,
        ssh_failure_window_minutes=10,
        alert_recipients="admin@example.com",
    )
