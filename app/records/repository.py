"""SQL for coffee records. Identifiers come from constants; values are always bound."""

from typing import LiteralString

from psycopg import Connection, sql

from app.domain import CATEGORIES
from app.queries import Param, fetch_all
from app.records.schemas import CoffeeRecord, GroupBy, RecordFilters, SummaryGroup

COLUMNS = sql.SQL(", ").join(map(sql.Identifier, CoffeeRecord.model_fields))
AVERAGES = sql.SQL(", ").join(
    sql.SQL("round(avg({}), 2) as {}").format(sql.Identifier(column), sql.Identifier(alias))
    for alias in SummaryGroup.model_fields
    if (column := alias.removeprefix("avg_")) != alias
)


def list_records[Row](
    conn: Connection[Row], filters: RecordFilters, after_id: int, limit: int
) -> list[CoffeeRecord]:
    """Records with an ID above `after_id`, in ID order.

    Seeking by ID uses the primary key, so a deep page does not read the ones before it.
    """
    where, params = _where(filters)
    query = sql.SQL("""
        select {columns}
        from coffee_records
        where id > %(after_id)s and {where}
        order by id
        limit %(limit)s
    """).format(columns=COLUMNS, where=where)
    return fetch_all(conn, CoffeeRecord, query, params | {"after_id": after_id, "limit": limit})


def summarize_records[Row](
    conn: Connection[Row], filters: RecordFilters, group_by: GroupBy
) -> list[SummaryGroup]:
    """Count and averages of each group, in natural order (Low, Medium, High; 2, 9, 10)."""
    group = sql.SQL("floor({})" if group_by == "coffee_intake" else "{}").format(
        sql.Identifier(group_by)
    )
    where, params = _where(filters)
    query = sql.SQL("""
        select {group}::text as "group", count(*) as count, {averages}
        from coffee_records
        where {where}
        group by {group}
        order by {group}
    """).format(group=group, averages=AVERAGES, where=where)
    groups = fetch_all(conn, SummaryGroup, query, params)
    if order := CATEGORIES.get(group_by):
        groups.sort(key=lambda row: order.index(row.group))
    return groups


def _where(filters: RecordFilters) -> tuple[sql.Composed, dict[str, Param]]:
    """The WHERE condition of the filters in use, and its parameters."""
    conditions: list[sql.Composable] = [sql.SQL("true")]  # valid SQL when there are no filters
    params: dict[str, Param] = {}

    def add(template: LiteralString, column: str, name: str, value: Param) -> None:
        conditions.append(sql.SQL(template).format(sql.Identifier(column), sql.Placeholder(name)))
        params[name] = value

    for column, options in filters.choices().items():
        if options:
            add("{} = any({})", column, column, list(options))
    for column, flag in filters.flags().items():
        if flag is not None:
            add("{} = {}", column, column, flag)
    for column, (low, high) in filters.ranges().items():
        if low is not None:
            add("{} >= {}", column, f"min_{column}", low)
        if high is not None:
            add("{} <= {}", column, f"max_{column}", high)
    return sql.SQL(" and ").join(conditions), params
