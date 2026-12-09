from decimal import Decimal

import pytest
from psycopg import errors, sql

from app.domain import CATEGORIES, RANGES
from tests.rows import Db

Value = str | int | bytes | Decimal | None

FILE_HASH = "a" * 64

VALID_RECORD: dict[str, Value] = {
    "id": 1,
    "age": 40,
    "gender": "Female",
    "country": "Germany",
    "coffee_intake": Decimal("2.5"),
    "caffeine_mg": Decimal("240.1"),
    "sleep_hours": Decimal("7.5"),
    "sleep_quality": "Good",
    "bmi": Decimal("23.4"),
    "heart_rate": 70,
    "stress_level": "Low",
    "physical_activity_hours": Decimal("3.5"),
    "health_issues": "None",
    "occupation": "Office",
    "smoking": False,
    "alcohol_consumption": True,
    "source_hash": FILE_HASH,
    "source_line": 2,
}

VALID_AUDIT: dict[str, Value] = {
    "source_hash": FILE_HASH,
    "source_line": 2,
    "event": "invalid",
    "reason": "Age: out of range",
    "raw_line": b"1,212\x00\xff",
    "previous_values": None,
}


def insert(db: Db, table: str, row: dict[str, Value]) -> None:
    db.execute(
        sql.SQL("insert into {} ({}) values ({})").format(
            sql.Identifier(table),
            sql.SQL(", ").join(map(sql.Identifier, row)),
            sql.SQL(", ").join(sql.Placeholder() * len(row)),
        ),
        list(row.values()),
    )


def insert_record(db: Db, **overrides: Value) -> None:
    insert(db, "coffee_records", VALID_RECORD | overrides)


def insert_audit(db: Db, **overrides: Value) -> None:
    insert(db, "ingest_audit", VALID_AUDIT | overrides)


# Built from the Python rules, so these tests fail if SQL and Python drift apart.
INTEGERS = {"id", "age", "heart_rate"}
LIMITS = [(column, Decimal(value)) for column, limits in RANGES.items() for value in limits]
OUTSIDE = [
    (column, value)
    for column, (low, high) in RANGES.items()
    for step in [Decimal(1) if column in INTEGERS else Decimal("0.01")]
    for value in (low - step, high + step)
]


def test_tables_live_in_the_test_schema(db: Db, test_schema: str) -> None:
    rows = db.execute(
        "select table_name from information_schema.tables where table_schema = %s", [test_schema]
    ).fetchall()
    assert set(rows) == {("coffee_records",), ("ingest_audit",)}


@pytest.mark.parametrize(("column", "value"), LIMITS)
def test_record_accepts_range_limits(db: Db, column: str, value: Decimal) -> None:
    insert_record(db, **{column: value})


@pytest.mark.parametrize(("column", "value"), OUTSIDE)
def test_record_rejects_values_outside_range(db: Db, column: str, value: Decimal) -> None:
    # Above the maximum, `id` fails on its integer type rather than on a CHECK.
    with pytest.raises((errors.CheckViolation, errors.NumericValueOutOfRange)):
        insert_record(db, **{column: value})


@pytest.mark.parametrize("column", ["coffee_intake", "caffeine_mg", "sleep_hours", "bmi"])
def test_record_rejects_nan(db: Db, column: str) -> None:
    with pytest.raises(errors.CheckViolation):
        insert_record(db, **{column: Decimal("NaN")})


@pytest.mark.parametrize(
    ("column", "value"),
    [(column, value) for column, values in CATEGORIES.items() for value in values],
)
def test_record_accepts_known_categories(db: Db, column: str, value: str) -> None:
    insert_record(db, **{column: value})


@pytest.mark.parametrize("column", CATEGORIES)
@pytest.mark.parametrize("value", ["", "unknown", "good"])
def test_record_rejects_unknown_categories(db: Db, column: str, value: str) -> None:
    with pytest.raises(errors.CheckViolation):
        insert_record(db, **{column: value})


@pytest.mark.parametrize("country", ["", " Germany", "Germany "])
def test_record_rejects_untrimmed_country(db: Db, country: str) -> None:
    with pytest.raises(errors.CheckViolation):
        insert_record(db, country=country)


@pytest.mark.parametrize("column", list(VALID_RECORD))
def test_record_rejects_missing_values(db: Db, column: str) -> None:
    with pytest.raises(errors.NotNullViolation):
        insert_record(db, **{column: None})


def test_record_id_is_unique(db: Db) -> None:
    insert_record(db)
    with pytest.raises(errors.UniqueViolation):
        insert_record(db, age=41)


def test_record_keeps_decimals_exactly(db: Db) -> None:
    insert_record(db, bmi=Decimal("23.456789"))
    row = db.execute("select bmi from coffee_records").fetchone()
    assert row == (Decimal("23.456789"),)


def test_audit_keeps_original_bytes(db: Db) -> None:
    insert_audit(db)
    row = db.execute("select raw_line from ingest_audit").fetchone()
    assert row == (VALID_AUDIT["raw_line"],)


def test_audit_key_is_hash_line_and_event(db: Db) -> None:
    insert_audit(db)
    insert_audit(db, event="corrected")
    insert_audit(db, source_line=3)
    insert_audit(db, source_hash="b" * 64)
    with pytest.raises(errors.UniqueViolation):
        insert_audit(db)


@pytest.mark.parametrize("event", ["corrected", "invalid", "duplicate", "superseded"])
def test_audit_requires_original_row(db: Db, event: str) -> None:
    insert_audit(db, event=event)
    with pytest.raises(errors.CheckViolation):
        insert_audit(db, event=event, source_line=3, raw_line=None)


def test_audit_requires_previous_values_when_replaced(db: Db) -> None:
    insert_audit(db, event="replaced", raw_line=None, previous_values='{"age": 40}')
    with pytest.raises(errors.CheckViolation):
        insert_audit(db, event="replaced", source_line=3)


def test_audit_blank_line_has_no_content(db: Db) -> None:
    insert_audit(db, event="blank", raw_line=None)
    with pytest.raises(errors.CheckViolation):
        insert_audit(db, event="blank", source_line=3)


def test_audit_rejects_unknown_event(db: Db) -> None:
    with pytest.raises(errors.CheckViolation):
        insert_audit(db, event="lost")


@pytest.mark.parametrize("value", ["", "xyz", "A" * 64])
def test_source_hash_must_be_sha256_hex(db: Db, value: str) -> None:
    with pytest.raises(errors.CheckViolation):
        insert_audit(db, source_hash=value)


def test_records_have_only_the_measured_indexes(db: Db, test_schema: str) -> None:
    """Every index slows down the load, so each one must earn its place (see NOTES.md)."""
    rows = db.execute(
        "select indexname from pg_indexes where schemaname = %s and tablename = 'coffee_records'",
        [test_schema],
    ).fetchall()
    assert set(rows) == {
        ("coffee_records_pkey",),
        ("coffee_records_age_idx",),
        ("coffee_records_coffee_intake_idx",),
    }
