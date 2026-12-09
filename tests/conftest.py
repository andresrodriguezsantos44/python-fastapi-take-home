from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo

from app.config import settings
from app.main import app
from tests.rows import Db

SCHEMA_DIR = Path(__file__).parent.parent / "db" / "init"


@pytest.fixture
def client() -> Iterator[TestClient]:
    # Using TestClient as a context manager runs the app lifespan (opens the DB pool).
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def test_schema() -> Iterator[str]:
    """Apply db/init/*.sql to a throwaway schema, so tests never touch the loaded data."""
    name = f"test_{uuid4().hex}"
    identifier = sql.Identifier(name)
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        conn.execute(sql.SQL("create schema {}").format(identifier))
        try:
            # Only the test schema is on the path: unqualified SQL cannot reach `public`.
            conn.execute(sql.SQL("set search_path to {}").format(identifier))
            for path in sorted(SCHEMA_DIR.glob("*.sql")):
                conn.execute(path.read_bytes())
            yield name
        finally:
            conn.execute(sql.SQL("drop schema {} cascade").format(identifier))


@pytest.fixture
def db(test_schema: str) -> Iterator[Db]:
    """A connection to the test schema. Everything a test writes is rolled back."""
    with psycopg.connect(settings.database_url) as conn:
        conn.execute(sql.SQL("set search_path to {}").format(sql.Identifier(test_schema)))
        yield conn
        conn.rollback()


@pytest.fixture
def committed_db(test_schema: str) -> Iterator[str]:
    """URL of the test schema, for tests that need real commits. Tables are emptied afterwards."""
    url = make_conninfo(settings.database_url, options=f"-c search_path={test_schema}")
    yield url
    with psycopg.connect(url) as conn:
        conn.execute("set lock_timeout to '5s'")  # fail, rather than hang, if a test leaks a lock
        conn.execute("truncate coffee_records, ingest_audit")
