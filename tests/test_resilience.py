import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.config import settings
from app.main import app
from tests.rows import Db


@pytest.fixture
def api(committed_db: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """The API with a single database connection and short time limits."""
    monkeypatch.setattr(settings, "database_url", committed_db)
    monkeypatch.setattr(settings, "db_pool_size", 1)
    monkeypatch.setattr(settings, "db_pool_timeout", 0.3)
    monkeypatch.setattr(settings, "db_statement_timeout", 0.3)
    # Unhandled errors become a 500 response, as on a real server.
    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


class ErrorBody(BaseModel):
    detail: str


def assert_unavailable(api: TestClient, path: str) -> None:
    response = api.get(path)
    assert response.status_code == 503
    assert response.headers["retry-after"] == "5"
    detail = ErrorBody.model_validate_json(response.content).detail.lower()
    assert "try again" in detail
    assert "postgres" not in detail  # no internals


def wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not condition():
        assert time.monotonic() < deadline, "condition not met in 5 s"
        time.sleep(0.01)


def lock_table(blocker: Db) -> None:
    """Make every query on the table wait."""
    # Postgres drops the lock after 3 s, so an API without time limits fails instead of hanging.
    blocker.execute("set idle_in_transaction_session_timeout = '3s'")
    blocker.execute("lock table coffee_records in access exclusive mode")


@pytest.mark.parametrize("path", ["/records", "/records/summary", "/health"])
def test_exhausted_pool(api: TestClient, path: str) -> None:
    with app.state.pool.connection():  # the only one
        assert_unavailable(api, path)
    assert api.get(path).status_code == 200


@pytest.mark.parametrize("path", ["/records", "/records/summary"])
def test_slow_query(api: TestClient, committed_db: str, path: str) -> None:
    with psycopg.connect(committed_db) as blocker:
        lock_table(blocker)
        assert_unavailable(api, path)
        blocker.rollback()
    assert api.get(path).status_code == 200


def test_connection_closed_while_idle(api: TestClient, committed_db: str) -> None:
    """What a Postgres restart does to the connections in the pool."""
    with app.state.pool.connection() as conn:
        pid = conn.info.backend_pid
    with psycopg.connect(committed_db, autocommit=True) as admin:
        admin.execute("select pg_terminate_backend(%s)", [pid])
        alive = "select 1 from pg_stat_activity where pid = %s"
        wait_until(lambda: admin.execute(alive, [pid]).fetchone() is None)

    assert api.get("/records").status_code == 200


def test_connection_closed_during_a_query(
    api: TestClient, committed_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with (
        ThreadPoolExecutor() as executor,
        psycopg.connect(committed_db) as blocker,
        psycopg.connect(committed_db, autocommit=True) as admin,
    ):
        with app.state.pool.connection() as conn:
            pid = conn.info.backend_pid
            conn.execute("set statement_timeout = 0")
        lock_table(blocker)
        request = executor.submit(assert_unavailable, api, "/records")
        waiting = "select 1 from pg_locks where pid = %s and not granted"
        wait_until(lambda: admin.execute(waiting, [pid]).fetchone() is not None)
        admin.execute("select pg_terminate_backend(%s)", [pid])
        request.result(timeout=5)  # raises if the check failed
        blocker.rollback()
    assert api.get("/records").status_code == 200


def test_programming_errors_are_not_disguised(api: TestClient, committed_db: str) -> None:
    """Retrying cannot fix a bug, so it must stay a 500."""
    with psycopg.connect(committed_db) as conn:
        conn.execute("alter table coffee_records rename to hidden")
    try:
        assert api.get("/records").status_code == 500
    finally:
        with psycopg.connect(committed_db) as conn:
            conn.execute("alter table hidden rename to coffee_records")


def test_100_simultaneous_requests(committed_db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "database_url", committed_db)
    with (
        TestClient(app, raise_server_exceptions=False) as client,
        ThreadPoolExecutor(100) as executor,
    ):
        responses = list(executor.map(lambda _: client.get("/records"), range(100)))
    assert {response.status_code for response in responses} == {200}
