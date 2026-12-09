"""Load a coffee health CSV into Postgres."""

import csv
import hashlib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import BinaryIO, NamedTuple

from psycopg import Connection, sql

from app.ingest.cleaning import HEADER, Accepted, Blank, Record, Rejected, clean_line
from app.queries import fetch_all, fetch_one

MAX_HEADER_BYTES = 64 * 1024
NO_RECORD = (None,) * len(Record._fields)

# Temporary: private to this connection and gone when the transaction ends. Record columns take
# their types from coffee_records, but are nullable because invalid lines have no values.
RECORD_COLUMNS = sql.SQL(", ").join(map(sql.Identifier, Record._fields))
CREATE_STAGING = sql.SQL("""
    create temp table staging on commit drop as
    select null::bigint as source_line,
           null::text as outcome,
           null::text as reason,
           null::bytea as raw_line,
           {}
    from coffee_records
    with no data
""").format(RECORD_COLUMNS)
COPY_STAGING = sql.SQL("copy staging from stdin")

# An arbitrary number that identifies "a coffee load" among Postgres advisory locks.
LOAD_LOCK = 20_261_209
MAX_ISSUES = 50


def _columns(table: str) -> sql.Composed:
    """Every record column, qualified: table.id, table.age, ..."""
    return sql.SQL(", ").join(sql.Identifier(table, field) for field in Record._fields)


# The last line of each repeated ID wins. The rest get their final outcome here.
RESOLVE_REPEATED = sql.SQL("""
    update staging s
    set outcome = case when ({s}) = ({kept}) then 'duplicate' else 'superseded' end,
        reason = case when ({s}) = ({kept})
            then 'Identical to line ' || kept.source_line
            else 'Same ID as line ' || kept.source_line || ', with different values'
        end
    from (
        select id, max(source_line) as source_line
        from staging
        where id is not null
        group by id
        having count(*) > 1
    ) repeated
    join staging kept on kept.source_line = repeated.source_line
    where s.id = repeated.id and s.source_line <> kept.source_line
""").format(s=_columns("s"), kept=_columns("kept"))

# A line keeps its first audit entry, so loading the same file again adds nothing.
AUDIT_EXCEPTIONS = sql.SQL("""
    insert into ingest_audit (source_hash, source_line, event, reason, raw_line)
    select %s, source_line, outcome, reason, raw_line
    from staging
    where outcome <> 'clean'
    on conflict do nothing
""")

AUDIT_REPLACED = sql.SQL("""
    insert into ingest_audit (source_hash, source_line, event, reason, previous_values)
    select c.source_hash, c.source_line, 'replaced',
           'Replaced by line ' || s.source_line || ' of file ' || %s, to_jsonb(c)
    from coffee_records c
    join staging s on s.id = c.id
    where s.outcome in ('clean', 'corrected') and ({c}) is distinct from ({s})
    on conflict do nothing
""").format(c=_columns("c"), s=_columns("s"))

# The audit holds one previous version per line. If that line already had a different one, the
# insert above skipped it, and updating the record would lose its current values.
COUNT_UNSAVED_VERSIONS = sql.SQL("""
    select count(*)
    from coffee_records c
    join staging s on s.id = c.id
    where s.outcome in ('clean', 'corrected') and ({c}) is distinct from ({s})
        and not exists (
            select from ingest_audit a
            where a.source_hash = c.source_hash and a.source_line = c.source_line
                and a.event = 'replaced' and a.previous_values = to_jsonb(c)
        )
""").format(c=_columns("c"), s=_columns("s"))

MERGE_RECORDS = sql.SQL("""
    with merged as (
        merge into coffee_records c
        using (select * from staging where outcome in ('clean', 'corrected')) s
        on c.id = s.id
        when matched and ({c}) is distinct from ({s}) then
            update set ({columns}, source_hash, source_line) = ({s}, %(hash)s, s.source_line)
        when not matched then
            insert ({columns}, source_hash, source_line) values ({s}, %(hash)s, s.source_line)
        returning merge_action() as action
    )
    select count(*) filter (where action = 'INSERT') as inserted,
           count(*) filter (where action = 'UPDATE') as updated
    from merged
""").format(columns=RECORD_COLUMNS, c=_columns("c"), s=_columns("s"))

# These two read the final tables, not the counts reported by the statements above.
COUNT_SAVED = sql.SQL("""
    select count(*)
    from staging s
    join coffee_records c on c.id = s.id and ({c}) = ({s})
    where s.outcome in ('clean', 'corrected')
""").format(c=_columns("c"), s=_columns("s"))

COUNT_AUDITED = sql.SQL("""
    select count(*)
    from staging s
    join ingest_audit a
        on a.source_hash = %s and a.source_line = s.source_line and a.event = s.outcome
""")

COUNT_OUTCOMES = sql.SQL("select outcome, count(*) from staging group by outcome")

SELECT_ISSUES = sql.SQL("""
    select source_line as line, outcome, reason
    from staging
    where outcome not in ('clean', 'corrected')
    order by source_line
    limit %s
""")


StagingRow = tuple[int | str | bytes | Decimal | None, ...]


class LoadError(Exception):
    """The file cannot be loaded at all. The message is meant for the person running it."""


@dataclass(frozen=True, slots=True)
class Staged:
    source_hash: str
    lines: int


class Issue(NamedTuple):
    line: int
    outcome: str
    reason: str


@dataclass(frozen=True, slots=True)
class Count:
    count: int


@dataclass(frozen=True, slots=True)
class OutcomeCount:
    outcome: str
    count: int


@dataclass(frozen=True, slots=True)
class Merged:
    inserted: int
    updated: int


@dataclass(frozen=True, slots=True)
class Summary:
    lines: int
    outcomes: dict[str, int]  # lines by final outcome; adds up to `lines`
    inserted: int
    updated: int
    table_rows: int
    issues: list[Issue]  # at most MAX_ISSUES

    @property
    def loaded(self) -> int:
        return self.outcomes.get("clean", 0) + self.outcomes.get("corrected", 0)


def load[Row](conn: Connection[Row], path: Path) -> Summary:
    """Load the file in one transaction: every line is accounted for, or nothing changes."""
    with conn.transaction():
        # Released by Postgres when the transaction ends, even if this process dies.
        conn.execute("select pg_advisory_xact_lock(%s)", [LOAD_LOCK])
        staged = stage(conn, path)
        conn.execute("analyze staging")  # temporary tables have no statistics otherwise

        conn.execute(RESOLVE_REPEATED)
        conn.execute(AUDIT_EXCEPTIONS, [staged.source_hash])
        conn.execute(AUDIT_REPLACED, [staged.source_hash])
        _check_previous_versions_are_saved(conn)
        merged = fetch_one(conn, Merged, MERGE_RECORDS, {"hash": staged.source_hash})

        outcomes = fetch_all(conn, OutcomeCount, COUNT_OUTCOMES)
        summary = Summary(
            lines=staged.lines,
            outcomes={row.outcome: row.count for row in outcomes},
            inserted=merged.inserted,
            updated=merged.updated,
            table_rows=fetch_one(conn, Count, "select count(*) from coffee_records").count,
            issues=fetch_all(conn, Issue, SELECT_ISSUES, [MAX_ISSUES]),
        )
        _check_nothing_was_lost(conn, summary, staged.source_hash)

        conn.execute("drop table staging")
        conn.execute("analyze coffee_records")  # fresh statistics for the API's queries
    return summary


def _check_previous_versions_are_saved[Row](conn: Connection[Row]) -> None:
    """Must run before the merge, while the previous versions still exist."""
    unsaved = fetch_one(conn, Count, COUNT_UNSAVED_VERSIONS).count
    if unsaved:
        raise LoadError(
            f"Load cancelled, nothing was changed: {unsaved} record(s) would be overwritten "
            "without a copy of their current values in ingest_audit."
        )


def _check_nothing_was_lost[Row](conn: Connection[Row], summary: Summary, source_hash: str) -> None:
    saved = fetch_one(conn, Count, COUNT_SAVED).count
    audited = fetch_one(conn, Count, COUNT_AUDITED, [source_hash]).count
    expected_audited = summary.lines - summary.outcomes.get("clean", 0)
    if (
        sum(summary.outcomes.values()) != summary.lines
        or saved != summary.loaded
        or audited != expected_audited
    ):
        raise LoadError(
            f"Load cancelled, nothing was changed: {summary.lines} lines were read, but "
            f"{saved} of {summary.loaded} records and {audited} of {expected_audited} "
            "exceptions were saved."
        )


def stage[Row](conn: Connection[Row], path: Path) -> Staged:
    """Copy every line after the header to the temporary table `staging`.

    Reads one line at a time, so memory use does not depend on the file size.
    """
    try:
        with path.open("rb") as file:
            return _stage(conn, file)
    except OSError as error:
        raise LoadError(f"Cannot read {path}: {error.strerror}") from error


def _stage[Row](conn: Connection[Row], file: BinaryIO) -> Staged:
    header = file.readline(MAX_HEADER_BYTES)
    _check_header(header)
    digest = hashlib.sha256(header)
    lines = 0

    with conn.cursor() as cursor:
        cursor.execute(CREATE_STAGING)
        with cursor.copy(COPY_STAGING) as copy:
            for lines, raw in enumerate(file, start=1):
                digest.update(raw)
                copy.write_row(_staging_row(lines + 1, raw))  # the header is line 1

    return Staged(digest.hexdigest(), lines)


def _staging_row(line_number: int, raw: bytes) -> StagingRow:
    content = raw.rstrip(b"\r\n")
    match clean_line(raw):
        case Accepted(record, ()):
            return (line_number, "clean", None, content, *record)
        case Accepted(record, corrections):
            return (line_number, "corrected", "; ".join(corrections), content, *record)
        case Rejected(reasons):
            return (line_number, "invalid", "; ".join(reasons), content, *NO_RECORD)
        case Blank():
            return (line_number, "blank", "Empty line", None, *NO_RECORD)


def _check_header(raw: bytes) -> None:
    try:
        # utf-8-sig drops the byte order mark that spreadsheet exports add.
        fields = next(csv.reader([raw.decode("utf-8-sig").rstrip("\r\n")], strict=True), [])
    except (UnicodeDecodeError, csv.Error):
        fields = []
    if tuple(fields) != HEADER:
        raise LoadError(f"Unexpected header. The first line must be: {','.join(HEADER)}")
