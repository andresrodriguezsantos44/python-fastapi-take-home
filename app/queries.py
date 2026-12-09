"""Run a query and get typed rows: each one is an instance of `row_type`."""

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import LiteralString

from psycopg import Connection, sql
from psycopg.rows import class_row

Query = LiteralString | sql.SQL | sql.Composed
Param = str | int | Decimal | bytes | list[str] | None
Params = Sequence[Param] | Mapping[str, Param]


def fetch_all[Row, T](
    conn: Connection[Row], row_type: type[T], query: Query, params: Params = ()
) -> list[T]:
    """The query must return one column per field of `row_type`, with the same names."""
    with conn.cursor(row_factory=class_row(row_type)) as cursor:
        return cursor.execute(query, params).fetchall()


def fetch_one[Row, T](
    conn: Connection[Row], row_type: type[T], query: Query, params: Params = ()
) -> T:
    (row,) = fetch_all(conn, row_type, query, params)
    return row
