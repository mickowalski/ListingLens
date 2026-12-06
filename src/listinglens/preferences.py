"""Catalogue options and criteria validation for the preferences agent."""

from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, Literal, TypedDict

from psycopg import Connection, sql
from psycopg.rows import tuple_row
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationInfo, field_validator

from listinglens.catalogue.importer import COLUMNS, NUMERIC_MAX_INTEGER_DIGITS, NUMERIC_MAX_SCALE


DEFAULT_LIMIT = 10
MAX_LIMIT = 100


class CriteriaError(ValueError):
    """A proposal is incompatible with the available catalogue options."""


class Operator(StrEnum):
    EQ = "eq"
    MIN = "min"
    MAX = "max"


class SearchField(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    column: str
    kind: str
    unit: str | None

    @property
    def operators(self) -> tuple[Operator, ...]:
        if self.kind in ("integer", "decimal"):
            return (Operator.EQ, Operator.MIN, Operator.MAX)
        return (Operator.EQ,)


_DISTANCE_COLUMNS = {column for column, _ in COLUMNS.values() if column.endswith("_distance")}
_FIELD_NAMES = {
    "type": "property_type",
    "price": "price_pln",
    **{column: f"{column}_km" for column in _DISTANCE_COLUMNS},
}
_FIELD_UNITS = {
    "price": "PLN",
    "square_meters": "m²",
    "latitude": "°",
    "longitude": "°",
    **dict.fromkeys(_DISTANCE_COLUMNS, "km"),
}
SEARCH_FIELDS = {
    _FIELD_NAMES.get(column, column): SearchField(column=column, kind=kind, unit=_FIELD_UNITS.get(column))
    for column, kind in COLUMNS.values()
    if column not in ("source_listing_id", "city")
}
SORT_FIELDS = (
    "observation_id", "source_listing_id", "observation_month", "city",
    *SEARCH_FIELDS, "price_per_square_meter_pln", "preference_score",
)
_NONNEGATIVE_FIELDS = {"price_pln", "square_meters", "rooms", "floor_count", "poi_count"} | {
    _FIELD_NAMES[column] for column in _DISTANCE_COLUMNS
}
_POLISH_DIACRITICS = str.maketrans("ąćęłńóśźż", "acelnoszz")

FilterValue = int | float | Decimal | str | bool


class Criterion(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    field: str
    operator: Operator
    value: FilterValue

    @field_validator("field")
    @classmethod
    def validate_field(cls, field: str) -> str:
        if field not in SEARCH_FIELDS:
            raise ValueError(f"Unsupported search field: {field!r}.")
        return field

    @field_validator("operator", mode="before")
    @classmethod
    def validate_operator(cls, operator: object, info: ValidationInfo) -> object:
        field = info.data.get("field")
        if field is None:
            return operator
        supported = SEARCH_FIELDS[field].operators
        if not isinstance(operator, str) or operator not in supported:
            raise ValueError(f"{field} supports only these operators: {', '.join(supported)}.")
        return Operator(operator)

    @field_validator("value", mode="before")
    @classmethod
    def normalize_value(cls, value: object, info: ValidationInfo) -> object:
        field = info.data.get("field")
        if field is None:
            return value
        kind = SEARCH_FIELDS[field].kind
        if kind == "boolean":
            if not isinstance(value, bool):
                raise ValueError(f"{field} requires true or false.")
            return value
        if kind == "text":
            if not isinstance(value, str) or not value.strip() or "\x00" in value:
                raise ValueError(f"{field} requires a catalogue label.")
            return value.strip()

        # Pydantic serializes Decimal values as strings in JSON to preserve their precision.
        decimal_string = info.mode == "json" and isinstance(value, str)
        if isinstance(value, bool) or not (isinstance(value, (int, float, Decimal)) or decimal_string):
            raise ValueError(f"{field} requires a number.")
        try:
            number = Decimal(str(value)) if isinstance(value, float) else Decimal(value)
        except InvalidOperation:
            raise ValueError(f"{field} requires a number.") from None
        if not number.is_finite():
            raise ValueError(f"{field} requires a finite number.")
        if number.is_zero():
            number = Decimal(0)
        if (
            number.adjusted() >= NUMERIC_MAX_INTEGER_DIGITS
            or number.as_tuple().exponent < -NUMERIC_MAX_SCALE
            or (field in _NONNEGATIVE_FIELDS and number < 0)
        ):
            raise ValueError(f"Value outside supported range for {field}.")
        return number


class SortOrder(BaseModel):
    """Sort matching offers by one catalogue or report column."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    field: str = Field(json_schema_extra={"enum": list(SORT_FIELDS)})
    direction: Literal["asc", "desc"]

    @field_validator("field")
    @classmethod
    def validate_field(cls, field: str) -> str:
        if field not in SORT_FIELDS:
            raise ValueError(f"Unsupported sort field: {field!r}.")
        return field


def _parse_sort_orders(value: object) -> object:
    # Accept earlier criteria with null or a single sort object.
    if value is None:
        return ()
    if isinstance(value, (SortOrder, dict)):
        return (value,)
    if isinstance(value, list):
        return tuple(value)
    return value


type SortOrders = Annotated[tuple[SortOrder, ...], BeforeValidator(_parse_sort_orders)]


class SearchCriteria(BaseModel):
    """A proposal for one historical month. None explicitly selects all covered cities."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    observation_month: date
    cities: tuple[str, ...] | None
    hard_requirements: tuple[Criterion, ...] = ()
    preferences: tuple[Criterion, ...] = ()
    limit: int = Field(default=DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)
    sort: SortOrders = Field(default=(), description="Sort keys in priority order. An empty list uses the default ranking.")

    @property
    def sort_order(self) -> tuple[SortOrder, ...]:
        """Return the ranking before the final city and listing ID tie-breakers."""
        order = self.sort
        if self.preferences:
            order = (
                SortOrder(field="preference_score", direction="desc"),
                *(key for key in order if key.field != "preference_score"),
            )
        if all(key.field != "price_pln" for key in order):
            order = (*order, SortOrder(field="price_pln", direction="asc"))
        return order

    @field_validator("observation_month")
    @classmethod
    def validate_observation_month(cls, month: date) -> date:
        if type(month) is not date or month.day != 1:
            raise ValueError("Use the first day of the observation month.")
        return month

    @field_validator("cities")
    @classmethod
    def validate_cities(cls, cities: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if cities is not None and (not cities or any(not city.strip() or "\x00" in city for city in cities)):
            raise ValueError("Supply at least one city or explicitly select all cities.")
        return cities

    @field_validator("preferences")
    @classmethod
    def validate_preferences(cls, preferences: tuple[Criterion, ...]) -> tuple[Criterion, ...]:
        if len(set(preferences)) != len(preferences):
            raise ValueError("Each preference must be distinct.")
        return preferences


class FieldOptions(TypedDict):
    kind: str
    unit: str | None
    operators: tuple[Operator, ...]
    labels: list[str] | None


class SearchOptions(TypedDict):
    cities_by_month: dict[str, list[str]]
    fields: dict[str, FieldOptions]
    default_limit: int
    max_limit: int


def get_search_options(connection: Connection) -> SearchOptions:
    """Read the available months, cities and filter options as JSON-compatible metadata."""
    text_fields = {name: field for name, field in SEARCH_FIELDS.items() if field.kind == "text"}
    label_query = sql.SQL("SELECT {} FROM listing_observations").format(
        sql.SQL(", ").join(
            sql.SQL("array_agg(DISTINCT {column} ORDER BY {column}) FILTER (WHERE {column} IS NOT NULL)")
            .format(column=sql.Identifier(field.column))
            for field in text_fields.values()
        )
    )
    cities_by_month: dict[str, list[str]] = {}
    with connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute("""
            SELECT DISTINCT observation_month, city
            FROM listing_observations
            ORDER BY observation_month, city
        """)
        for month, city in cursor:
            cities_by_month.setdefault(month.isoformat(), []).append(city)
        cursor.execute(label_query)
        labels = {name: values or [] for name, values in zip(text_fields, cursor.fetchone(), strict=True)}

    return {
        "cities_by_month": cities_by_month,
        "fields": {
            name: {"kind": field.kind, "unit": field.unit, "operators": field.operators, "labels": labels.get(name)}
            for name, field in SEARCH_FIELDS.items()
        },
        "default_limit": DEFAULT_LIMIT,
        "max_limit": MAX_LIMIT,
    }


def _city_key(city: str) -> str:
    return city.strip().casefold().translate(_POLISH_DIACRITICS)


def validate_search_criteria[CriteriaT: SearchCriteria](criteria: CriteriaT, options: SearchOptions) -> CriteriaT:
    """Check a typed proposal against catalogue coverage and return canonical city labels."""
    month = criteria.observation_month.isoformat()
    cities_by_month = options["cities_by_month"]
    if not cities_by_month.get(month):
        raise CriteriaError(f"The catalogue has no observations for {month[:7]}.")

    for criterion in (*criteria.hard_requirements, *criteria.preferences):
        labels = options["fields"][criterion.field]["labels"]
        if labels is not None and criterion.value not in labels:
            allowed = ", ".join(labels) if labels else "(no values in the catalogue)"
            raise CriteriaError(f"Unknown {criterion.field} label {criterion.value!r}. Available labels: {allowed}.")

    if criteria.cities is None:
        return criteria
    covered = {_city_key(city): city for month_cities in cities_by_month.values() for city in month_cities}
    available = set(cities_by_month[month])
    canonical = []
    outside = []
    absent = []
    for city in criteria.cities:
        label = covered.get(_city_key(city))
        if label is None:
            outside.append(city)
        elif label not in available:
            absent.append(label)
        else:
            canonical.append(label)
    if outside or absent:
        errors = []
        if outside:
            errors.append(f"Outside the catalogue: {', '.join(outside)}.")
        if absent:
            errors.append(f"No observations for {month[:7]}: {', '.join(absent)}.")
        raise CriteriaError(" ".join(errors))
    return criteria.model_copy(update={"cities": tuple(dict.fromkeys(canonical))})
