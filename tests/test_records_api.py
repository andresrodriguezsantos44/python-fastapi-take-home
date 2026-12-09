from collections import defaultdict
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import BaseModel

from app.config import settings
from app.domain import CATEGORIES
from app.ingest.cleaning import Record
from app.ingest.loader import load
from app.main import app
from app.records import repository
from app.records.schemas import RecordFilters, RecordPage, RecordSummary, SummaryGroup
from tests.rows import Db, StoredRecord, records

DATASET = Path(__file__).parent.parent / "data" / "coffee_health_raw.csv"

Predicate = Callable[[StoredRecord], bool]


@pytest.fixture(scope="module")
def loaded_url(test_schema: str) -> Iterator[str]:
    """The real dataset, loaded once into the test schema."""
    url = make_conninfo(settings.database_url, options=f"-c search_path={test_schema}")
    try:
        with psycopg.connect(url) as conn:
            load(conn, DATASET)
        yield url
    finally:
        with psycopg.connect(url) as conn:
            conn.execute("set lock_timeout to '5s'")
            conn.execute("truncate coffee_records, ingest_audit")


@pytest.fixture(scope="module")
def api(loaded_url: str) -> Iterator[TestClient]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(settings, "database_url", loaded_url)
        with TestClient(app) as client:
            yield client


@pytest.fixture(scope="module")
def rows(loaded_url: str) -> list[StoredRecord]:
    """Every record, read without the API: the expected results are computed from these."""
    with psycopg.connect(loaded_url) as conn:
        return records(conn)


class ErrorDetail(BaseModel):
    loc: list[str | int]
    msg: str


class ErrorBody(BaseModel):
    detail: list[ErrorDetail]


def get_page(api: TestClient, query: str) -> RecordPage:
    response = api.get(f"/records?{query}")
    assert response.status_code == 200, response.text
    return RecordPage.model_validate_json(response.content, strict=True)


def get_error(api: TestClient, query: str) -> ErrorDetail:
    response = api.get(f"/records?{query}")
    assert response.status_code == 422, response.text
    (error,) = ErrorBody.model_validate_json(response.content).detail
    return error


def get_ids(api: TestClient, query: str = "", limit: int = 200) -> list[int]:
    """Follow the cursor to the last page."""
    ids: list[int] = []
    after_id = 0
    while True:
        page = get_page(api, f"{query}&limit={limit}&after_id={after_id}")
        assert len(page.items) <= limit
        ids += [item.id for item in page.items]
        if page.next_after_id is None:
            return ids
        assert page.next_after_id == ids[-1]
        after_id = page.next_after_id


# --- Response and pagination --------------------------------------------------


def test_record_shape(api: TestClient) -> None:
    record = {
        "id": 12,
        "age": 29,
        "gender": "Male",
        "country": "Netherlands",
        "coffee_intake": 4.1,
        "caffeine_mg": 385.2,
        "sleep_hours": 6.5,
        "sleep_quality": "Good",
        "bmi": 23.1,
        "heart_rate": 80,
        "stress_level": "Low",
        "physical_activity_hours": 8.9,
        "health_issues": "None",
        "occupation": "Office",
        "smoking": False,
        "alcohol_consumption": True,
    }
    assert api.get("/records?after_id=11&limit=1").json() == {
        "items": [record],
        "next_after_id": 12,
    }
    assert list(record) == list(Record._fields)


def test_page_size_defaults_to_50(api: TestClient, rows: list[StoredRecord]) -> None:
    page = get_page(api, "")
    assert [item.id for item in page.items] == [r.id for r in rows[:50]]
    assert page.next_after_id == rows[49].id


@pytest.mark.parametrize("limit", [200, 137])
def test_all_pages_return_each_record_once(
    api: TestClient, rows: list[StoredRecord], limit: int
) -> None:
    ids = get_ids(api, limit=limit)
    assert len(ids) == 9_975
    assert ids == [r.id for r in rows]


def test_full_last_page_has_no_next(api: TestClient, rows: list[StoredRecord]) -> None:
    page = get_page(api, f"limit=5&after_id={rows[-6].id}")
    assert len(page.items) == 5
    assert page.next_after_id is None


@pytest.mark.parametrize("query", ["after_id=2147483647", "country=Atlantis", "country=O'Brien"])
def test_no_results(api: TestClient, query: str) -> None:
    assert api.get(f"/records?{query}").json() == {"items": [], "next_after_id": None}


# --- Filters ------------------------------------------------------------------

FILTERS: list[tuple[str, Predicate]] = [
    ("country=Germany", lambda r: r.country == "Germany"),
    ("country=south%20korea", lambda r: r.country == "South Korea"),
    ("country=USA&country=UK", lambda r: r.country in ("USA", "UK")),
    ("gender=Other", lambda r: r.gender == "Other"),
    ("gender=Male&gender=Other", lambda r: r.gender != "Female"),
    ("sleep_quality=Poor", lambda r: r.sleep_quality == "Poor"),
    ("stress_level=High&stress_level=Medium", lambda r: r.stress_level != "Low"),
    ("health_issues=Severe", lambda r: r.health_issues == "Severe"),
    ("health_issues=None", lambda r: r.health_issues == "None"),
    ("occupation=Student", lambda r: r.occupation == "Student"),
    ("smoking=true", lambda r: r.smoking),
    ("smoking=0", lambda r: not r.smoking),
    ("alcohol_consumption=false", lambda r: not r.alcohol_consumption),
    ("min_age=60", lambda r: r.age >= 60),
    ("max_age=20", lambda r: r.age <= 20),
    ("min_age=30&max_age=30", lambda r: r.age == 30),
    ("min_coffee_intake=5.5", lambda r: float(r.coffee_intake) >= 5.5),
    ("max_coffee_intake=0", lambda r: r.coffee_intake == 0),
    ("min_sleep_hours=9", lambda r: r.sleep_hours >= 9),
    ("max_sleep_hours=4.2", lambda r: float(r.sleep_hours) <= 4.2),
    ("min_bmi=33.3", lambda r: float(r.bmi) >= 33.3),
    ("max_bmi=17", lambda r: r.bmi <= 17),
]


@pytest.mark.parametrize(("query", "matches"), FILTERS, ids=[query for query, _ in FILTERS])
def test_filter(api: TestClient, rows: list[StoredRecord], query: str, matches: Predicate) -> None:
    expected = [r.id for r in rows if matches(r)]
    assert 0 < len(expected) < len(rows)  # a filter that changes nothing proves nothing
    assert get_ids(api, query) == expected


def test_combined_filters_narrow_the_result(api: TestClient, rows: list[StoredRecord]) -> None:
    steps: list[tuple[str, Predicate]] = [
        ("country=Germany&country=Italy", lambda r: r.country in ("Germany", "Italy")),
        ("&smoking=true", lambda r: r.smoking),
        ("&min_age=40", lambda r: r.age >= 40),
        ("&sleep_quality=Good", lambda r: r.sleep_quality == "Good"),
    ]
    query, expected = "", rows
    for extra, matches in steps:
        query += extra
        narrowed = [r for r in expected if matches(r)]
        assert 0 < len(narrowed) < len(expected)
        assert get_ids(api, query) == [r.id for r in narrowed]
        expected = narrowed


# --- Invalid parameters -------------------------------------------------------


@pytest.mark.parametrize(
    "query",
    [
        "limit=0",
        "limit=201",
        "limit=ten",
        "after_id=-1",
        "after_id=2147483648",
        "cuntry=Germany",
        "offset=10",
        "gender=Robot",
        "gender=female",
        "gender=Male&gender=Robot",
        "sleep_quality=",
        "stress_level=Extreme",
        "health_issues=Fatal",
        "occupation=Pilot",
        "smoking=maybe",
        "country=",
        "country=1;drop table coffee_records",
        "country=a%00b",
        "&".join(["country=Germany"] * 51),
        "min_age=old",
        "min_age=30.5",
        "min_age=-1",
        "min_age=" + "9" * 5000,
        "min_bmi=nan",
        "max_bmi=inf",
        "min_bmi=1e999999",
        "min_bmi=1e-999999",
    ],
    ids=lambda query: query[:40],
)
def test_invalid_parameter(api: TestClient, query: str) -> None:
    response = api.get(f"/records?{query}")
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("limit", ["min", "max"])
@pytest.mark.parametrize("field", ["coffee_intake", "sleep_hours", "bmi"])
@pytest.mark.parametrize("path", ["/records", "/records/summary"])
def test_zero_with_a_huge_exponent_is_zero(
    api: TestClient, path: str, field: str, limit: str
) -> None:
    # Postgres cannot store this exponent, but it is a valid way to write 0.
    response, zero = (api.get(f"{path}?{limit}_{field}={v}") for v in ("0E-16384", "0"))
    assert response.status_code == zero.status_code == 200, response.text
    assert response.content == zero.content


@pytest.mark.parametrize("field", ["age", "coffee_intake", "sleep_hours", "bmi"])
def test_inverted_range(api: TestClient, field: str) -> None:
    error = get_error(api, f"min_{field}=20&max_{field}=10")
    assert f"min_{field} must not be greater than max_{field}" in error.msg


def test_error_names_the_parameter(api: TestClient) -> None:
    assert get_error(api, "limit=201").loc == ["query", "limit"]


# --- Summary ------------------------------------------------------------------

# For each average: the value in one record, and the result in the summary.
AVERAGES: list[tuple[Callable[[StoredRecord], int | Decimal], Callable[[SummaryGroup], float]]] = [
    (lambda r: r.age, lambda g: g.avg_age),
    (lambda r: r.coffee_intake, lambda g: g.avg_coffee_intake),
    (lambda r: r.caffeine_mg, lambda g: g.avg_caffeine_mg),
    (lambda r: r.sleep_hours, lambda g: g.avg_sleep_hours),
    (lambda r: r.bmi, lambda g: g.avg_bmi),
    (lambda r: r.heart_rate, lambda g: g.avg_heart_rate),
    (lambda r: r.physical_activity_hours, lambda g: g.avg_physical_activity_hours),
]
GROUP_OF: dict[str, Callable[[StoredRecord], str]] = {
    "country": lambda r: r.country,
    "gender": lambda r: r.gender,
    "sleep_quality": lambda r: r.sleep_quality,
    "stress_level": lambda r: r.stress_level,
    "health_issues": lambda r: r.health_issues,
    "occupation": lambda r: r.occupation,
    "coffee_intake": lambda r: str(int(r.coffee_intake)),
}


def get_summary(api: TestClient, query: str) -> RecordSummary:
    response = api.get(f"/records/summary?{query}")
    assert response.status_code == 200, response.text
    return RecordSummary.model_validate_json(response.content, strict=True)


@pytest.mark.parametrize("query", ["", "country=Germany&country=Italy&smoking=true&min_age=30"])
@pytest.mark.parametrize("group_by", GROUP_OF)
def test_summary(api: TestClient, rows: list[StoredRecord], group_by: str, query: str) -> None:
    expected: dict[str, list[StoredRecord]] = defaultdict(list)
    for r in rows:
        if not query or (r.country in ("Germany", "Italy") and r.smoking and r.age >= 30):
            expected[GROUP_OF[group_by](r)].append(r)

    summary = get_summary(api, f"group_by={group_by}&{query}")

    assert summary.group_by == group_by
    assert {g.group: g.count for g in summary.groups} == {
        name: len(members) for name, members in expected.items()
    }
    for group in summary.groups:
        members = expected[group.group]
        for value_of, average_of in AVERAGES:
            average = sum(float(value_of(r)) for r in members) / len(members)
            # Half a cent for rounding to two decimals, plus room for float error.
            assert average_of(group) == pytest.approx(average, abs=0.00501)


@pytest.mark.parametrize(("query", "_"), FILTERS, ids=[query for query, _ in FILTERS])
def test_summary_counts_what_the_list_returns(api: TestClient, query: str, _: Predicate) -> None:
    summary = get_summary(api, query)
    assert summary.total == len(get_ids(api, query))
    assert summary.total == sum(group.count for group in summary.groups)


def test_summary_groups_by_country_by_default(api: TestClient) -> None:
    summary = get_summary(api, "")
    assert (summary.group_by, summary.total) == ("country", 9_975)
    names = [group.group for group in summary.groups]
    assert len(names) == 20
    assert names == sorted(names)


@pytest.mark.parametrize("group_by", CATEGORIES)
def test_summary_keeps_the_natural_order(api: TestClient, group_by: str) -> None:
    names = [group.group for group in get_summary(api, f"group_by={group_by}").groups]
    assert names == [name for name in CATEGORIES[group_by] if name in names]
    assert len(names) > 1


def test_summary_orders_coffee_as_numbers(
    db: Db, test_schema: str, rows: list[StoredRecord]
) -> None:
    # No real record reaches 10 cups. This edited copy hides the table until the rollback.
    db.execute(
        sql.SQL(
            "create temp table coffee_records on commit drop as select * from {} where id = any(%s)"
        ).format(sql.Identifier(test_schema, "coffee_records")),
        [[r.id for r in rows[:4]]],
    )
    for row, cups in zip(rows, ["10.5", "9", "2.99", "2"], strict=False):
        db.execute(
            "update pg_temp.coffee_records set coffee_intake = %s::numeric where id = %s",
            [cups, row.id],
        )
    groups = repository.summarize_records(db, RecordFilters(), "coffee_intake")
    assert [(g.group, g.count) for g in groups] == [("2", 2), ("9", 1), ("10", 1)]


def test_summary_without_results(api: TestClient) -> None:
    summary = get_summary(api, "country=Atlantis")
    assert summary == RecordSummary(group_by="country", total=0, groups=[])


@pytest.mark.parametrize(
    "query", ["group_by=age", "group_by=", "limit=10", "min_age=20&max_age=10", "gender=Robot"]
)
def test_summary_invalid_parameter(api: TestClient, query: str) -> None:
    assert api.get(f"/records/summary?{query}").status_code == 422


# --- Documentation ------------------------------------------------------------


class Parameter(BaseModel):
    name: str


class Operation(BaseModel):
    parameters: list[Parameter] = []


class ApiPath(BaseModel):
    get: Operation


class ApiDocs(BaseModel):
    paths: dict[str, ApiPath]


def test_parameters_are_documented(api: TestClient) -> None:
    docs = ApiDocs.model_validate_json(api.get("/openapi.json").content)
    names = {parameter.name for parameter in docs.paths["/records"].get.parameters}
    assert {"after_id", "limit", "country", "smoking", "min_age", "max_bmi"} <= names
    assert len(names) == 18
