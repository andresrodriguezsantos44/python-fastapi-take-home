"""Rows as stored in the database, for tests to compare against."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from psycopg import Connection

from app.queries import fetch_all

Db = Connection[tuple[object, ...]]


@dataclass(frozen=True)
class StoredRecord:
    id: int
    age: int
    gender: str
    country: str
    coffee_intake: Decimal
    caffeine_mg: Decimal
    sleep_hours: Decimal
    sleep_quality: str
    bmi: Decimal
    heart_rate: int
    stress_level: str
    physical_activity_hours: Decimal
    health_issues: str
    occupation: str
    smoking: bool
    alcohol_consumption: bool
    source_hash: str
    source_line: int


@dataclass(frozen=True)
class AuditEntry:
    source_hash: str
    source_line: int
    event: str
    reason: str
    raw_line: bytes | None
    previous_values: dict[str, int | float | str | bool] | None
    recorded_at: datetime


@dataclass(frozen=True)
class StagedLine:
    source_line: int
    outcome: str
    reason: str | None
    raw_line: bytes | None
    id: int | None
    country: str | None


def records(db: Db) -> list[StoredRecord]:
    return fetch_all(db, StoredRecord, "select * from coffee_records order by id")


def audit(db: Db) -> list[AuditEntry]:
    return fetch_all(
        db,
        AuditEntry,
        """
        select source_hash, source_line, event, reason, raw_line, previous_values,
               recorded_at
        from ingest_audit
        order by source_hash, source_line, event
        """,
    )


def staged_lines(db: Db) -> list[StagedLine]:
    return fetch_all(
        db,
        StagedLine,
        """
        select source_line, outcome, reason, raw_line, id, country
        from staging
        order by source_line
        """,
    )
