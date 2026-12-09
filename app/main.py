import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.db import DbPool, create_pool
from app.records.router import router as records_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.pool = create_pool()
    yield
    app.state.pool.close()


app = FastAPI(title="Coffee Health API", lifespan=lifespan)
app.include_router(records_router)


@app.exception_handler(psycopg.OperationalError)
async def database_unavailable(request: Request, error: psycopg.OperationalError) -> JSONResponse:
    """Database down, no free connection, or query over the time limit: worth retrying."""
    logger.error("Database unavailable on %s: %r", request.url.path, error)
    return JSONResponse(
        status_code=503,
        content={"detail": "The database is busy or unavailable. Try again in a few seconds."},
        headers={"Retry-After": "5"},
    )


class Health(BaseModel):
    status: str
    database: str


@app.get("/health")
def health(pool: DbPool) -> Health:
    with pool.connection() as conn:
        conn.execute("select 1")
    return Health(status="ok", database="ok")
