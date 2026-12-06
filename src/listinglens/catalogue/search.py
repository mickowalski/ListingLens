"""Read historical observations and compare shortlists deterministically."""

from datetime import date
from decimal import Decimal

from psycopg import Connection, sql
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict

from listinglens.preferences import SEARCH_FIELDS, Criterion, FilterValue, Operator, SearchCriteria


_SQL_OPERATORS = {Operator.EQ: "=", Operator.MIN: ">=", Operator.MAX: "<="}
_SQL_SORT_DIRECTIONS = {"asc": sql.SQL("ASC"), "desc": sql.SQL("DESC")}


class Listing(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    observation_id: int
    source_listing_id: str
    observation_month: date
    city: str
    fields: dict[str, FilterValue | None]
    price_per_square_meter_pln: Decimal | None
    preference_matches: tuple[bool | None, ...]
    preference_score: int


class SearchResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    criteria: SearchCriteria
    match_count: int
    shortlist: tuple[Listing, ...]


class ScenarioComparison(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    baseline: SearchResult
    scenario: SearchResult

    @property
    def match_delta(self) -> int:
        return self.scenario.match_count - self.baseline.match_count

    @property
    def added(self) -> tuple[Listing, ...]:
        baseline_ids = {listing.observation_id for listing in self.baseline.shortlist}
        return tuple(listing for listing in self.scenario.shortlist if listing.observation_id not in baseline_ids)

    @property
    def removed(self) -> tuple[Listing, ...]:
        scenario_ids = {listing.observation_id for listing in self.scenario.shortlist}
        return tuple(listing for listing in self.baseline.shortlist if listing.observation_id not in scenario_ids)

    @property
    def shortlist_changed(self) -> bool:
        baseline_ids = tuple(listing.observation_id for listing in self.baseline.shortlist)
        scenario_ids = tuple(listing.observation_id for listing in self.scenario.shortlist)
        return baseline_ids != scenario_ids


def _predicate(criterion: Criterion) -> sql.Composed:
    return sql.SQL("{} {} %s").format(
        sql.Identifier(SEARCH_FIELDS[criterion.field].column),
        sql.SQL(_SQL_OPERATORS[criterion.operator]),
    )


def search_catalogue(connection: Connection, criteria: SearchCriteria) -> SearchResult:
    """Filter the catalogue and sort the full set of matches before limiting it."""
    conditions = [sql.SQL("observation_month = %s")]
    params = [criterion.value for criterion in criteria.preferences]
    params.append(criteria.observation_month)
    if criteria.cities is not None:
        conditions.append(sql.SQL("city = ANY(%s)"))
        params.append(list(criteria.cities))
    for requirement in criteria.hard_requirements:
        conditions.append(_predicate(requirement))
        params.append(requirement.value)
    params.append(criteria.limit)

    order_by = sql.SQL('preference_score DESC, price_pln, city COLLATE "C", source_listing_id COLLATE "C"')
    if criteria.sort is not None:
        order_by = sql.SQL("{} {} NULLS LAST, {}").format(
            sql.Identifier(criteria.sort.field), _SQL_SORT_DIRECTIONS[criteria.sort.direction], order_by
        )

    query = sql.SQL("""
        WITH eligible AS (
            SELECT observation_id, source_listing_id, observation_month, city, {fields},
                   CASE WHEN square_meters > 0 THEN round(price / square_meters, 2) END
                       AS price_per_square_meter_pln,
                   ARRAY[{preferences}]::boolean[] AS preference_matches
            FROM listing_observations
            WHERE {conditions}
        )
        SELECT eligible.*, count(*) OVER () AS match_count,
               cardinality(array_positions(preference_matches, TRUE)) AS preference_score
        FROM eligible
        ORDER BY {order_by}
        LIMIT %s
    """).format(
        fields=sql.SQL(", ").join(
            sql.SQL("{} AS {}").format(sql.Identifier(field.column), sql.Identifier(name))
            for name, field in SEARCH_FIELDS.items()
        ),
        preferences=sql.SQL(", ").join(map(_predicate, criteria.preferences)),
        conditions=sql.SQL(" AND ").join(conditions),
        order_by=order_by,
    )
    with connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute(query, params)
        rows = cursor.fetchall()

    shortlist = tuple(
        Listing(
            observation_id=row["observation_id"],
            source_listing_id=row["source_listing_id"],
            observation_month=row["observation_month"],
            city=row["city"],
            fields={name: row[name] for name in SEARCH_FIELDS},
            price_per_square_meter_pln=row["price_per_square_meter_pln"],
            preference_matches=tuple(row["preference_matches"]),
            preference_score=row["preference_score"],
        )
        for row in rows
    )
    return SearchResult(
        criteria=criteria,
        match_count=rows[0]["match_count"] if rows else 0,
        shortlist=shortlist,
    )
