from __future__ import annotations

import pytest
from sqlalchemy.orm import sessionmaker

from logmon.db import Base, make_engine, make_session_factory


@pytest.fixture
def session_factory(tmp_path) -> sessionmaker:
    engine = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(engine)  # stands in for the table rsyslog owns
    yield make_session_factory(engine)
    engine.dispose()
