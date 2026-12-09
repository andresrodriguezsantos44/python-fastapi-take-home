"""What a valid coffee record is: shared by the loader and the API.

The same rules exist as CHECK constraints in db/init; tests/test_schema.py keeps both in step.
"""

import re
from typing import Literal, NamedTuple, get_args

Gender = Literal["Male", "Female", "Other"]
SleepQuality = Literal["Poor", "Fair", "Good", "Excellent"]
StressLevel = Literal["Low", "Medium", "High"]
HealthIssues = Literal["None", "Mild", "Moderate", "Severe"]
Occupation = Literal["Office", "Healthcare", "Service", "Student", "Other"]

CATEGORIES: dict[str, tuple[str, ...]] = {
    "gender": get_args(Gender),
    "sleep_quality": get_args(SleepQuality),
    "stress_level": get_args(StressLevel),
    "health_issues": get_args(HealthIssues),
    "occupation": get_args(Occupation),
}


class Range(NamedTuple):
    """Inclusive limits."""

    low: int
    high: int


RANGES: dict[str, Range] = {
    "id": Range(1, 2**31 - 1),  # Postgres `integer`
    "age": Range(18, 110),
    "coffee_intake": Range(0, 20),
    "caffeine_mg": Range(0, 2000),
    "sleep_hours": Range(1, 20),
    "bmi": Range(10, 80),
    "heart_rate": Range(25, 200),
    "physical_activity_hours": Range(0, 80),
}

COUNTRY = re.compile(r"[^\W\d_](?:[^\W\d_]|[ .,'’()&-]){1,59}")
NOT_A_COUNTRY = {"na", "nan", "none", "null", "unknown"}


def normalize_country(text: str) -> str:
    """Canonical spelling of a country name. Raises ValueError if it cannot be one."""
    name = " ".join(text.split())
    if not COUNTRY.fullmatch(name) or name.lower() in NOT_A_COUNTRY:
        raise ValueError("is not a country name")
    if len(name) <= 3:  # UK, USA, UAE: no full country name is this short
        return name.upper()
    # Mixed case is kept, because title() would break "Trinidad and Tobago".
    return name.title() if name.isupper() or name.islower() else name
