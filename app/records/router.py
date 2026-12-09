from typing import Annotated

from fastapi import APIRouter, Query

from app.db import DbPool
from app.records import repository
from app.records.schemas import RecordPage, RecordQuery, RecordSummary, SummaryQuery

router = APIRouter(prefix="/records", tags=["records"])


@router.get("")
def list_records(pool: DbPool, query: Annotated[RecordQuery, Query()]) -> RecordPage:
    """List coffee records in ID order, one page at a time."""
    with pool.connection() as conn:
        # One extra row tells whether there is another page, without counting them all.
        records = repository.list_records(conn, query, query.after_id, query.limit + 1)
    items = records[: query.limit]
    has_more = len(records) > query.limit
    return RecordPage(items=items, next_after_id=items[-1].id if has_more else None)


@router.get("/summary")
def summarize_records(pool: DbPool, query: Annotated[SummaryQuery, Query()]) -> RecordSummary:
    """Count and averages per group, for the records that match the filters."""
    with pool.connection() as conn:
        groups = repository.summarize_records(conn, query, query.group_by)
    return RecordSummary(
        group_by=query.group_by, total=sum(group.count for group in groups), groups=groups
    )
