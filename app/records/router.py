from typing import Annotated

from fastapi import APIRouter, Query

from app.db import Conn
from app.records import repository
from app.records.schemas import RecordPage, RecordQuery

router = APIRouter(prefix="/records", tags=["records"])


@router.get("")
def list_records(conn: Conn, query: Annotated[RecordQuery, Query()]) -> RecordPage:
    """List coffee records in ID order, one page at a time."""
    # One extra row tells whether there is another page, without counting them all.
    records = repository.list_records(conn, query, query.after_id, query.limit + 1)
    items = records[: query.limit]
    has_more = len(records) > query.limit
    return RecordPage(items=items, next_after_id=items[-1].id if has_more else None)
