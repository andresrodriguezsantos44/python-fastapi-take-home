import random
from decimal import Decimal
from pathlib import Path

import pytest

from app.ingest.cleaning import HEADER, Accepted, Blank, Record, Rejected, clean_line

DATASET = Path(__file__).parent.parent / "data" / "coffee_health_raw.csv"

VALID_FIELDS = {
    "ID": "1",
    "Age": "40",
    "Gender": "Female",
    "Country": "Germany",
    "Coffee_Intake": "2.5",
    "Caffeine_mg": "240.1",
    "Sleep_Hours": "7.5",
    "Sleep_Quality": "Good",
    "BMI": "23.4",
    "Heart_Rate": "70",
    "Stress_Level": "Low",
    "Physical_Activity_Hours": "3.5",
    "Health_Issues": "None",
    "Occupation": "Office",
    "Smoking": "0",
    "Alcohol_Consumption": "1",
}

VALID_RECORD = Record(
    id=1,
    age=40,
    gender="Female",
    country="Germany",
    coffee_intake=Decimal("2.5"),
    caffeine_mg=Decimal("240.1"),
    sleep_hours=Decimal("7.5"),
    sleep_quality="Good",
    bmi=Decimal("23.4"),
    heart_rate=70,
    stress_level="Low",
    physical_activity_hours=Decimal("3.5"),
    health_issues="None",
    occupation="Office",
    smoking=False,
    alcohol_consumption=True,
)


def line(**overrides: str) -> bytes:
    return ",".join((VALID_FIELDS | overrides).values()).encode()


def accepted(raw: bytes) -> Accepted:
    result = clean_line(raw)
    assert isinstance(result, Accepted), result
    return result


def rejected(raw: bytes) -> tuple[str, ...]:
    result = clean_line(raw)
    assert isinstance(result, Rejected), result
    return result.reasons


def test_header_matches_the_dataset() -> None:
    first = DATASET.read_bytes().splitlines()[0].decode("utf-8-sig")
    assert tuple(first.split(",")) == HEADER == tuple(VALID_FIELDS)


@pytest.mark.parametrize("ending", [b"", b"\n", b"\r\n"])
def test_clean_row_is_accepted_untouched(ending: bytes) -> None:
    assert clean_line(line() + ending) == Accepted(VALID_RECORD)


def test_quoted_fields_are_plain_csv_not_a_correction() -> None:
    quoted = ",".join(f'"{v}"' for v in VALID_FIELDS.values()).encode()
    assert clean_line(quoted) == Accepted(VALID_RECORD)


# --- Ranges and numbers -------------------------------------------------------

LIMITS = [
    ("ID", "1", "2147483647", "0", "2147483648"),
    ("Age", "18", "110", "17", "111"),
    ("Coffee_Intake", "0", "20", "-0.1", "20.1"),
    ("Caffeine_mg", "0", "2000", "-0.1", "2000.1"),
    ("Sleep_Hours", "1", "20", "0.9", "20.1"),
    ("BMI", "10", "80", "9.9", "80.1"),
    ("Heart_Rate", "25", "200", "24", "201"),
    ("Physical_Activity_Hours", "0", "80", "-0.1", "80.1"),
]
NUMERIC = [row[0] for row in LIMITS]
INTEGERS = ["ID", "Age", "Heart_Rate"]
DECIMALS = [column for column in NUMERIC if column not in INTEGERS]


@pytest.mark.parametrize(("column", "low", "high", "below", "above"), LIMITS)
def test_range_limits(column: str, low: str, high: str, below: str, above: str) -> None:
    index = HEADER.index(column)
    for value in (low, high):
        assert accepted(line(**{column: value})).record[index] == Decimal(value)
    for value in (below, above):
        (reason,) = rejected(line(**{column: value}))
        assert reason == f"{column}: {value} is outside {low} to {high}"


@pytest.mark.parametrize("column", NUMERIC)
@pytest.mark.parametrize(
    "value",
    ["thirty", "4O", "n/a", "nan", "inf", "1e1", "1_0", "+20", "٣٠", "20.", ".5", "9" * 5000],
)
def test_not_a_number(column: str, value: str) -> None:
    (reason,) = rejected(line(**{column: value}))
    assert reason.startswith(f"{column}: ")
    assert len(reason) < 120  # a huge value must not flood the report


@pytest.mark.parametrize("column", INTEGERS)
def test_integers_reject_decimals(column: str) -> None:
    assert rejected(line(**{column: "45.5"})) == (f"{column}: '45.5' is not a whole number",)


@pytest.mark.parametrize("column", DECIMALS)
def test_decimals_are_exact(column: str) -> None:
    record = accepted(line(**{column: "10.123456"})).record
    assert record[HEADER.index(column)] == Decimal("10.123456")


# --- Categories, booleans and country -----------------------------------------

CATEGORIES = {
    "Gender": ["Male", "Female", "Other"],
    "Sleep_Quality": ["Poor", "Fair", "Good", "Excellent"],
    "Stress_Level": ["Low", "Medium", "High"],
    "Health_Issues": ["None", "Mild", "Moderate", "Severe"],
    "Occupation": ["Office", "Healthcare", "Service", "Student", "Other"],
}
CATEGORY_VALUES = [(column, value) for column, values in CATEGORIES.items() for value in values]


@pytest.mark.parametrize(("column", "value"), CATEGORY_VALUES)
def test_category_is_accepted(column: str, value: str) -> None:
    result = accepted(line(**{column: value}))
    assert result.record[HEADER.index(column)] == value
    assert result.corrections == ()


@pytest.mark.parametrize(("column", "value"), CATEGORY_VALUES)
def test_category_case_is_fixed(column: str, value: str) -> None:
    for variant in (value.upper(), value.lower()):
        result = accepted(line(**{column: variant}))
        assert result.record[HEADER.index(column)] == value
        assert result.corrections == (f"{column}: '{variant}' -> '{value}'",)


@pytest.mark.parametrize("column", CATEGORIES)
@pytest.mark.parametrize("value", ["?", "N/A", "Goood"])
def test_unknown_category(column: str, value: str) -> None:
    (reason,) = rejected(line(**{column: value}))
    assert reason == f"{column}: '{value}' is not one of {', '.join(CATEGORIES[column])}"


BOOLEANS = ["Smoking", "Alcohol_Consumption"]


@pytest.mark.parametrize("column", BOOLEANS)
@pytest.mark.parametrize(
    ("value", "expected"),
    [("yes", True), ("Y", True), ("true", True), ("no", False), ("N", False), ("FALSE", False)],
)
def test_boolean_words_are_fixed(column: str, value: str, expected: bool) -> None:
    result = accepted(line(**{column: value}))
    assert result.record[HEADER.index(column)] is expected
    assert result.corrections == (f"{column}: '{value}' -> '{int(expected)}'",)


@pytest.mark.parametrize("column", BOOLEANS)
@pytest.mark.parametrize("value", ["2", "-1", "maybe", "1.0"])
def test_unknown_boolean(column: str, value: str) -> None:
    assert rejected(line(**{column: value})) == (f"{column}: '{value}' is not 0 or 1",)


@pytest.mark.parametrize(
    "value", ["South Korea", "UK", "UAE", "Côte d'Ivoire", "Guinea-Bissau", "Trinidad and Tobago"]
)
def test_country_is_kept(value: str) -> None:
    result = accepted(line(Country=value))
    assert result.record.country == value
    assert result.corrections == ()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("SWEDEN", "Sweden"),
        ("italy", "Italy"),
        ("south korea", "South Korea"),
        ("South  Korea", "South Korea"),
        ("usa", "USA"),
        ("Uk", "UK"),
    ],
)
def test_country_is_fixed(value: str, expected: str) -> None:
    result = accepted(line(Country=value))
    assert result.record.country == expected
    assert result.corrections == (f"Country: '{value}' -> '{expected}'",)


@pytest.mark.parametrize(
    "value", ["?", "N/A", "unknown", "NULL", "none", "na", "123", "-", "x" * 200]
)
def test_country_is_rejected(value: str) -> None:
    (reason,) = rejected(line(Country=value))
    assert reason.startswith("Country: ")
    assert len(reason) < 120


# --- Rules that apply to every column -----------------------------------------


@pytest.mark.parametrize("column", VALID_FIELDS)
def test_surrounding_space_is_fixed(column: str) -> None:
    value = VALID_FIELDS[column]
    result = accepted(line(**{column: f"\t{value}  "}))
    assert result.record == VALID_RECORD
    assert result.corrections == (f"{column}: {f'\t{value}  '!r} -> '{value}'",)


@pytest.mark.parametrize("column", VALID_FIELDS)
@pytest.mark.parametrize("value", ["", "  \t"])
def test_missing_value(column: str, value: str) -> None:
    assert rejected(line(**{column: value})) == (f"{column}: missing",)


def test_every_error_is_reported() -> None:
    assert rejected(line(Age="212", Gender="?", BMI="", Country=" Italy ")) == (
        "Age: 212 is outside 18 to 110",
        "Gender: '?' is not one of Male, Female, Other",
        "BMI: missing",
    )


def test_every_correction_is_reported() -> None:
    assert len(accepted(line(Gender="MALE", Country=" Italy ", Smoking="no")).corrections) == 3


# --- Damaged lines ------------------------------------------------------------


@pytest.mark.parametrize("raw", [b"", b"\n", b"\r\n", b"  \t \n"])
def test_blank_line(raw: bytes) -> None:
    assert clean_line(raw) == Blank()


def test_column_count() -> None:
    assert rejected(line() + b",extra") == ("Expected 16 columns, found 17",)
    assert rejected(b"1,40,Male") == ("Expected 16 columns, found 3",)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (line(Country='"Germany'), "Malformed CSV"),
        (line(Country="Ger\rmany"), "Malformed CSV"),
        (line(Country="Ger\x00many"), "Contains a null byte"),
        (line().replace(b"Germany", b"Espa\xf1a"), "Not valid UTF-8"),
        (line(Country="x" * 200_000), "Malformed CSV"),
    ],
    ids=["unclosed-quote", "stray-carriage-return", "null-byte", "latin-1", "huge-field"],
)
def test_damaged_line_is_rejected(raw: bytes, expected: str) -> None:
    (reason,) = rejected(raw)
    assert reason.startswith(expected)


def test_random_damage_never_raises() -> None:
    rng = random.Random(0)
    for _ in range(5000):
        raw = bytearray(line())
        for _ in range(rng.randint(1, 4)):
            raw[rng.randrange(len(raw))] = rng.randrange(256)
        clean_line(bytes(raw))


def test_whole_dataset() -> None:
    results = [clean_line(raw) for raw in DATASET.read_bytes().split(b"\n")[1:-1]]
    assert len(results) == 10_015
    assert sum(isinstance(r, Rejected) for r in results) == 25
    assert sum(isinstance(r, Blank) for r in results) == 3
