from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mise.api.app import create_app
from mise.config import Settings
from mise.db import Database
from mise.seed import seed_cohort_if_empty


@pytest.fixture()
def test_db(tmp_path: Path) -> Database:
    db_file = tmp_path / "test_mise.db"
    db = Database(f"sqlite:///{db_file}")
    db.create_all()
    with db.session() as session:
        seed_cohort_if_empty(session)
    yield db
    db.engine.dispose()


@pytest.fixture()
def client(test_db: Database) -> TestClient:
    settings = Settings(mise_database_url=test_db.database_url, mise_llm_provider="demo")
    app = create_app(database=test_db, settings=settings)
    with TestClient(app) as tc:
        yield tc
