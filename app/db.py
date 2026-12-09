from typing import Annotated

from fastapi import Depends, Request
from psycopg import Connection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import ConnectionPool

from app.config import settings

Pool = ConnectionPool[Connection[DictRow]]


def create_pool() -> Pool:
    """Create and open a connection pool. Called once per app lifespan."""
    pool: Pool = ConnectionPool(
        settings.database_url,
        connection_class=Connection[DictRow],
        kwargs={"row_factory": dict_row, "connect_timeout": 5},
        min_size=1,
        max_size=settings.db_pool_size,
        timeout=settings.db_pool_timeout,
        configure=_limit_query_time,
        # Replace connections that died, for example in a Postgres restart, before using them.
        check=ConnectionPool.check_connection,
        # Retries get further apart, for 5 minutes by default, so a recovered database could go
        # unnoticed. Giving up early is safe: the next request starts a new attempt.
        reconnect_timeout=5,
        open=False,
    )
    pool.open(wait=True)
    return pool


def _limit_query_time[Row](conn: Connection[Row]) -> None:
    milliseconds = round(settings.db_statement_timeout * 1000)
    conn.execute("select set_config('statement_timeout', %s, false)", [str(milliseconds)])
    conn.commit()


async def get_pool(request: Request) -> Pool:
    """FastAPI dependency. Endpoints borrow a connection themselves, inside their own thread.

    A dependency that yields the connection can deadlock under load: it takes one worker thread
    to borrow it and another to run the endpoint. If every thread is waiting to borrow, the
    requests that already hold a connection never get a thread to finish and return it.
    """
    pool: Pool = request.app.state.pool
    return pool


DbPool = Annotated[Pool, Depends(get_pool)]
