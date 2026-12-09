"""Decide whether one CSV line is loaded, corrected or rejected. No I/O here."""

import csv
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import NamedTuple

from app.domain import CATEGORIES, RANGES, normalize_country


class Record(NamedTuple):
    """One valid row, in CSV column order."""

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


@dataclass(frozen=True, slots=True)
class Accepted:
    record: Record
    corrections: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Rejected:
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Blank:
    pass


Result = Accepted | Rejected | Blank


# Takes a non-empty, trimmed field and returns its canonical spelling. Raises ValueError with the
# reason when it is invalid.
Normalizer = Callable[[str], str]

INTEGER = re.compile(r"-?[0-9]{1,10}")
DECIMAL = re.compile(r"-?[0-9]{1,10}(\.[0-9]{1,10})?")
BOOLEANS = {
    "0": "0",
    "no": "0",
    "n": "0",
    "false": "0",
    "1": "1",
    "yes": "1",
    "y": "1",
    "true": "1",
}


def _number(field: str, pattern: re.Pattern[str], kind: str) -> Normalizer:
    low, high = RANGES[field]

    def normalize(text: str) -> str:
        # The pattern excludes spellings Python accepts but we do not: 1_000, nan, 1e5, ٣.
        if not pattern.fullmatch(text):
            raise ValueError(f"{_quote(text)} is not {kind}")
        if not low <= Decimal(text) <= high:
            raise ValueError(f"{text} is outside {low} to {high}")
        return text

    return normalize


def _integer(field: str) -> Normalizer:
    return _number(field, INTEGER, "a whole number")


def _decimal(field: str) -> Normalizer:
    return _number(field, DECIMAL, "a number")


def _category(field: str) -> Normalizer:
    options = CATEGORIES[field]
    by_lowercase = {option.lower(): option for option in options}

    def normalize(text: str) -> str:
        option = by_lowercase.get(text.lower())
        if option is None:
            raise ValueError(f"{_quote(text)} is not one of {', '.join(options)}")
        return option

    return normalize


def _boolean(text: str) -> str:
    flag = BOOLEANS.get(text.lower())
    if flag is None:
        raise ValueError(f"{_quote(text)} is not 0 or 1")
    return flag


def _country(text: str) -> str:
    try:
        return normalize_country(text)
    except ValueError as error:
        raise ValueError(f"{_quote(text)} {error}") from None


COLUMNS: tuple[tuple[str, Normalizer], ...] = (
    ("ID", _integer("id")),
    ("Age", _integer("age")),
    ("Gender", _category("gender")),
    ("Country", _country),
    ("Coffee_Intake", _decimal("coffee_intake")),
    ("Caffeine_mg", _decimal("caffeine_mg")),
    ("Sleep_Hours", _decimal("sleep_hours")),
    ("Sleep_Quality", _category("sleep_quality")),
    ("BMI", _decimal("bmi")),
    ("Heart_Rate", _integer("heart_rate")),
    ("Stress_Level", _category("stress_level")),
    ("Physical_Activity_Hours", _decimal("physical_activity_hours")),
    ("Health_Issues", _category("health_issues")),
    ("Occupation", _category("occupation")),
    ("Smoking", _boolean),
    ("Alcohol_Consumption", _boolean),
)
HEADER = tuple(name for name, _ in COLUMNS)


def clean_line(raw: bytes) -> Result:
    """Clean one physical line. Never raises: a damaged line is a rejection."""
    if not raw.strip():
        return Blank()
    try:
        text = raw.rstrip(b"\r\n").decode()
    except UnicodeDecodeError:
        return Rejected(("Not valid UTF-8",))
    if "\0" in text:  # Postgres text cannot store it
        return Rejected(("Contains a null byte",))
    try:
        # One reader per line, so an unclosed quote cannot swallow the lines after it.
        fields = next(csv.reader([text], strict=True))
    except csv.Error as error:
        return Rejected((f"Malformed CSV: {error}",))
    return _clean_fields(fields)


def _clean_fields(fields: list[str]) -> Accepted | Rejected:
    if len(fields) != len(COLUMNS):
        return Rejected((f"Expected {len(COLUMNS)} columns, found {len(fields)}",))

    texts: list[str] = []
    corrections: list[str] = []
    reasons: list[str] = []
    for (name, normalize), field in zip(COLUMNS, fields, strict=True):
        trimmed = field.strip()
        if not trimmed:
            reasons.append(f"{name}: missing")
            continue
        try:
            text = normalize(trimmed)
        except ValueError as error:
            reasons.append(f"{name}: {error}")
            continue
        texts.append(text)
        if text != field:
            corrections.append(f"{name}: {_quote(field)} -> {_quote(text)}")

    if reasons:
        return Rejected(tuple(reasons))
    return Accepted(_to_record(texts), tuple(corrections))


def _to_record(texts: list[str]) -> Record:
    """Convert canonical texts, in column order, to their types."""
    (
        id,
        age,
        gender,
        country,
        coffee_intake,
        caffeine_mg,
        sleep_hours,
        sleep_quality,
        bmi,
        heart_rate,
        stress_level,
        physical_activity_hours,
        health_issues,
        occupation,
        smoking,
        alcohol_consumption,
    ) = texts
    return Record(
        id=int(id),
        age=int(age),
        gender=gender,
        country=country,
        coffee_intake=Decimal(coffee_intake),
        caffeine_mg=Decimal(caffeine_mg),
        sleep_hours=Decimal(sleep_hours),
        sleep_quality=sleep_quality,
        bmi=Decimal(bmi),
        heart_rate=int(heart_rate),
        stress_level=stress_level,
        physical_activity_hours=Decimal(physical_activity_hours),
        health_issues=health_issues,
        occupation=occupation,
        smoking=smoking == "1",
        alcohol_consumption=alcohol_consumption == "1",
    )


def _quote(text: str, limit: int = 40) -> str:
    """Quote a value for a message, making spaces visible and cutting huge values."""
    return repr(text if len(text) <= limit else f"{text[:limit]}…")
