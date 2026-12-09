"""What clients can ask for and what they get back."""

from collections.abc import Sequence
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.domain import (
    RANGES,
    Gender,
    HealthIssues,
    Occupation,
    SleepQuality,
    StressLevel,
    normalize_country,
)

Country = Annotated[str, AfterValidator(normalize_country)]
# Bounded so that a huge number is a 422 here rather than an error in Postgres.
Whole = Annotated[int, Field(ge=0, le=1000)]


def _plain_zero(value: Decimal) -> Decimal:
    """Zero keeps any exponent it was written with (0E-16384), and Postgres rejects huge ones."""
    return value or Decimal(0)


Number = Annotated[Decimal, Field(ge=0, le=1000, decimal_places=2), AfterValidator(_plain_zero)]


class RecordFilters(BaseModel):
    """Values of one filter are alternatives (OR); different filters combine (AND)."""

    model_config = ConfigDict(extra="forbid")  # a misspelled filter must not be ignored

    country: list[Country] = Field(
        default=[], max_length=50, description="Repeat to select several."
    )
    gender: list[Gender] = []
    sleep_quality: list[SleepQuality] = []
    stress_level: list[StressLevel] = []
    health_issues: list[HealthIssues] = []
    occupation: list[Occupation] = []
    smoking: bool | None = None
    alcohol_consumption: bool | None = None
    min_age: Whole | None = None
    max_age: Whole | None = None
    min_coffee_intake: Number | None = Field(default=None, description="Cups per day.")
    max_coffee_intake: Number | None = None
    min_sleep_hours: Number | None = Field(default=None, description="Hours per night.")
    max_sleep_hours: Number | None = None
    min_bmi: Number | None = None
    max_bmi: Number | None = None

    def choices(self) -> dict[str, Sequence[str]]:
        """Accepted values of each column; empty means any."""
        return {
            "country": self.country,
            "gender": self.gender,
            "sleep_quality": self.sleep_quality,
            "stress_level": self.stress_level,
            "health_issues": self.health_issues,
            "occupation": self.occupation,
        }

    def flags(self) -> dict[str, bool | None]:
        return {"smoking": self.smoking, "alcohol_consumption": self.alcohol_consumption}

    def ranges(self) -> dict[str, tuple[int | Decimal | None, int | Decimal | None]]:
        """Inclusive limits of each column."""
        return {
            "age": (self.min_age, self.max_age),
            "coffee_intake": (self.min_coffee_intake, self.max_coffee_intake),
            "sleep_hours": (self.min_sleep_hours, self.max_sleep_hours),
            "bmi": (self.min_bmi, self.max_bmi),
        }

    @model_validator(mode="after")
    def check_ranges(self) -> Self:
        for column, (low, high) in self.ranges().items():
            if low is not None and high is not None and low > high:
                raise ValueError(f"min_{column} must not be greater than max_{column}")
        return self


GroupBy = Literal[
    "country",
    "gender",
    "sleep_quality",
    "stress_level",
    "health_issues",
    "occupation",
    "coffee_intake",
]


class RecordQuery(RecordFilters):
    after_id: int = Field(
        default=0, ge=0, le=RANGES["id"].high, description="`next_after_id` of the previous page."
    )
    limit: int = Field(default=50, ge=1, le=200)


class SummaryQuery(RecordFilters):
    group_by: GroupBy = Field(
        default="country",
        description="`coffee_intake` groups by whole cups: 2 means 2.0 up to 2.99.",
    )


class CoffeeRecord(BaseModel):
    id: int
    age: int
    gender: Gender
    country: str
    coffee_intake: float
    caffeine_mg: float
    sleep_hours: float
    sleep_quality: SleepQuality
    bmi: float
    heart_rate: int
    stress_level: StressLevel
    physical_activity_hours: float
    health_issues: HealthIssues
    occupation: Occupation
    smoking: bool
    alcohol_consumption: bool


class RecordPage(BaseModel):
    items: list[CoffeeRecord]
    next_after_id: int | None = Field(
        description="Send it as `after_id` to get the next page. Null on the last page."
    )


class SummaryGroup(BaseModel):
    """Averages are rounded to two decimals."""

    group: str
    count: int
    avg_age: float
    avg_coffee_intake: float
    avg_caffeine_mg: float
    avg_sleep_hours: float
    avg_bmi: float
    avg_heart_rate: float
    avg_physical_activity_hours: float


class RecordSummary(BaseModel):
    group_by: GroupBy
    total: int = Field(description="Records that match the filters.")
    groups: list[SummaryGroup]
