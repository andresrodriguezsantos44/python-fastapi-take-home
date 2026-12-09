from collections.abc import Callable, Iterator
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo
from pydantic import BaseModel

from app.config import settings
from app.ingest.cleaning import Record
from app.ingest.loader import load
from app.main import app
from app.records.schemas import RecordPage
from tests.rows import StoredRecord, records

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


@pytest.mark.parametrize("field", ["age", "coffee_intake", "sleep_hours", "bmi"])
def test_inverted_range(api: TestClient, field: str) -> None:
    error = get_error(api, f"min_{field}=20&max_{field}=10")
    assert f"min_{field} must not be greater than max_{field}" in error.msg


def test_error_names_the_parameter(api: TestClient) -> None:
    assert get_error(api, "limit=201").loc == ["query", "limit"]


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
