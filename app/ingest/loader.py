"""Load a coffee health CSV into Postgres."""

import csv
import hashlib
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import BinaryIO

from psycopg import Connection, sql

from app.ingest.cleaning import HEADER, Accepted, Blank, Record, Rejected, clean_line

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

StagingRow = tuple[int | str | bytes | Decimal | None, ...]


class LoadError(Exception):
    """The file cannot be loaded at all. The message is meant for the person running it."""


@dataclass(frozen=True, slots=True)
class Staged:
    source_hash: str
    lines: int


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
