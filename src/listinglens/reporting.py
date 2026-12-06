"""Render historical catalogue reports from computed search results."""

from dataclasses import dataclass
from decimal import Decimal

from listinglens.catalogue.search import ScenarioComparison, SearchResult
from listinglens.preferences import SEARCH_FIELDS, Criterion, FilterValue, Operator, SortOrder


LISTING_COLUMNS = {
    "price_pln": "Asking price (PLN)",
    "square_meters": "Area (m²)",
    "rooms": "Rooms",
    "price_per_square_meter_pln": "PLN/m²",
}


@dataclass(frozen=True)
class ReportEvidence:
    baseline: SearchResult
    comparisons: tuple[ScenarioComparison, ...] = ()
    show_baseline: bool = True

    def sections(self) -> dict[int, SearchResult]:
        sections = {0: self.baseline} if self.show_baseline else {}
        sections.update({number: comparison.scenario for number, comparison in enumerate(self.comparisons, start=1)})
        return sections


def field_label(field: str) -> str:
    return field.removesuffix("_pln").removesuffix("_km").replace("_", " ")


def format_sort_order(sort: SortOrder | None) -> str:
    if sort is None:
        return "preferences matched, then lowest price"
    label = {
        "square_meters": "area",
        "price_per_square_meter_pln": "price per square metre",
        "preference_score": "preferences matched",
    }.get(sort.field, field_label(sort.field))
    direction = "ascending" if sort.direction == "asc" else "descending"
    return f"{label} ({direction})"


def format_criterion(criterion: Criterion) -> str:
    operator = {Operator.EQ: "=", Operator.MIN: "≥", Operator.MAX: "≤"}[criterion.operator]
    value = str(criterion.value).lower() if isinstance(criterion.value, bool) else str(criterion.value)
    unit = SEARCH_FIELDS[criterion.field].unit
    return f"{field_label(criterion.field)} {operator} {value}{f' {unit}' if unit else ''}"


def format_value(value: FilterValue | None) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, Decimal):
        return f"{value:,f}"
    return str(value)


def criterion_changes(comparison: ScenarioComparison) -> list[tuple[str, Criterion]]:
    baseline, scenario = comparison.baseline.criteria, comparison.scenario.criteria
    changes = []
    for label, previous, current in (
        ("requirement", baseline.hard_requirements, scenario.hard_requirements),
        ("preference", baseline.preferences, scenario.preferences),
    ):
        changes.extend((f"Removed {label}", criterion) for criterion in previous if criterion not in current)
        changes.extend((f"Added {label}", criterion) for criterion in current if criterion not in previous)
    return changes


def _render_search(result: SearchResult, baseline_fields: tuple[str, ...] = ()) -> str:
    criteria = result.criteria
    cities = ", ".join(criteria.cities) if criteria.cities is not None else "all covered cities"
    lines = [
        f"Historical listings · {criteria.observation_month:%Y-%m} · {cities}",
        f"Sort order  {format_sort_order(criteria.sort)}",
        f"Matches: {result.match_count} · Showing: {len(result.shortlist)}",
    ]
    if not result.shortlist:
        return "\n".join((*lines, "No matching listings."))

    criteria_fields = (criterion.field for criterion in (*criteria.hard_requirements, *criteria.preferences))
    sort_fields = (criteria.sort.field,) if criteria.sort else ()
    fields = [
        field for field in dict.fromkeys((*criteria_fields, *baseline_fields, *sort_fields))
        if field in SEARCH_FIELDS and field not in LISTING_COLUMNS
    ]
    headings = ["Observation", "Source ID", "City", "Month", *LISTING_COLUMNS.values()]
    for field in fields:
        unit = SEARCH_FIELDS[field].unit
        headings.append(f"{field_label(field).capitalize()}{f' ({unit})' if unit else ''}")
    show_preference_score = bool(criteria.preferences) or "preference_score" in sort_fields
    if show_preference_score:
        headings.append("Preferences matched")

    rows = [headings]
    for listing in result.shortlist:
        row = [
            f"#{listing.observation_id}", listing.source_listing_id, listing.city, f"{listing.observation_month:%Y-%m}",
            *(format_value(listing.fields.get(field)) for field in ("price_pln", "square_meters", "rooms")),
            format_value(listing.price_per_square_meter_pln),
            *(format_value(listing.fields.get(field)) for field in fields),
        ]
        if show_preference_score:
            row.append(f"{listing.preference_score}/{len(criteria.preferences)}")
        rows.append(row)

    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    lines.append(" | ".join(heading.ljust(width) for heading, width in zip(headings, widths, strict=True)).rstrip())
    lines.append("-+-".join("-" * width for width in widths))
    lines.extend(" | ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip() for row in rows[1:])
    return "\n".join(lines)


def render_report(evidence: ReportEvidence) -> str:
    sections = [_render_search(evidence.baseline)] if evidence.show_baseline else []
    for number, comparison in enumerate(evidence.comparisons, start=1):
        changes = criterion_changes(comparison)
        lines = [f"Scenario {number}"]
        lines.extend(f"{action}: {format_criterion(criterion)}" for action, criterion in changes)
        previous_sort = comparison.baseline.criteria.sort
        if previous_sort != comparison.scenario.criteria.sort:
            lines.append(f"Previous sort order  {format_sort_order(previous_sort)}")
        elif not changes:
            lines.append("Criteria unchanged.")
        lines.append(
            f"Matches compared with confirmed search: {comparison.match_delta:+d} "
            f"({comparison.baseline.match_count} → {comparison.scenario.match_count})"
        )
        for label, listings in (("Added to shortlist", comparison.added), ("Removed from shortlist", comparison.removed)):
            if listings:
                lines.append(f"{label}: {', '.join(f'#{listing.observation_id}' for listing in listings)}")
        if not comparison.shortlist_changed:
            lines.append("Shortlist unchanged.")
        elif not comparison.added and not comparison.removed:
            lines.append("Shortlist order changed.")
        lines.append(_render_search(comparison.scenario, tuple(criterion.field for _, criterion in changes)))
        sections.append("\n".join(lines))
    return "\n\n".join(sections)
