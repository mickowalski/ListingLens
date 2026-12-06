"""Render historical catalogue reports from computed search results."""

from dataclasses import dataclass
from decimal import Decimal
from functools import partial
from typing import Literal

from listinglens.catalogue.search import Listing, ScenarioComparison, SearchResult
from listinglens.preferences import SEARCH_FIELDS, Criterion, FilterValue, Operator, SortOrder


type ReportLanguage = Literal["en", "pl"]

LISTING_COLUMNS = {
    "price_pln": ("Asking price (PLN)", "Cena ofertowa (PLN)"),
    "square_meters": ("Area (m²)", "Powierzchnia (m²)"),
    "rooms": ("Rooms", "Pokoje"),
    "price_per_square_meter_pln": ("PLN/m²", "PLN/m²"),
}
_POLISH_FIELDS = {
    "observation_id": "ID obserwacji",
    "source_listing_id": "ID źródłowe",
    "observation_month": "miesiąc obserwacji",
    "city": "miasto",
    "property_type": "typ zabudowy",
    "square_meters": "powierzchnia",
    "rooms": "liczba pokoi",
    "floor": "piętro",
    "floor_count": "liczba pięter",
    "build_year": "rok budowy",
    "latitude": "szerokość geograficzna",
    "longitude": "długość geograficzna",
    "centre_distance_km": "odległość od centrum",
    "poi_count": "liczba punktów usługowych w okolicy",
    "school_distance_km": "odległość od szkoły",
    "clinic_distance_km": "odległość od przychodni",
    "post_office_distance_km": "odległość od poczty",
    "kindergarten_distance_km": "odległość od przedszkola",
    "restaurant_distance_km": "odległość od restauracji",
    "college_distance_km": "odległość od uczelni",
    "pharmacy_distance_km": "odległość od apteki",
    "ownership": "forma własności",
    "building_material": "materiał budynku",
    "condition": "stan mieszkania",
    "has_parking_space": "miejsce parkingowe",
    "has_balcony": "balkon",
    "has_elevator": "winda",
    "has_security": "ochrona",
    "has_storage_room": "komórka lokatorska",
    "price_pln": "cena",
    "price_per_square_meter_pln": "cena za m²",
    "preference_score": "liczba spełnionych preferencji",
}
_POLISH_NUMBER_FORMAT = str.maketrans(",.", " ,")


@dataclass(frozen=True)
class ReportEvidence:
    baseline: SearchResult
    comparisons: tuple[ScenarioComparison, ...] = ()
    show_baseline: bool = True
    language: ReportLanguage = "en"

    def sections(self) -> dict[int, SearchResult]:
        sections = {0: self.baseline} if self.show_baseline else {}
        sections.update({number: comparison.scenario for number, comparison in enumerate(self.comparisons, start=1)})
        return sections


def localize(language: ReportLanguage, english: str, polish: str) -> str:
    return polish if language == "pl" else english


def field_label(field: str, language: ReportLanguage = "en") -> str:
    if language == "pl" and field in _POLISH_FIELDS:
        return _POLISH_FIELDS[field]
    return field.removesuffix("_pln").removesuffix("_km").replace("_", " ")


def format_sort_order(order: tuple[SortOrder, ...], language: ReportLanguage = "en") -> str:
    separator = localize(language, ", then ", ", następnie ")
    return separator.join(_format_sort_key(key, language) for key in order)


def _format_sort_key(sort: SortOrder, language: ReportLanguage) -> str:
    label = field_label(sort.field, language)
    if language == "en":
        label = {
            "square_meters": "area",
            "price_per_square_meter_pln": "price per square metre",
            "preference_score": "preferences matched",
        }.get(sort.field, label)
    direction = (
        localize(language, "ascending", "rosnąco") if sort.direction == "asc"
        else localize(language, "descending", "malejąco")
    )
    return f"{label} ({direction})"


def format_criterion(criterion: Criterion, language: ReportLanguage = "en") -> str:
    operator = {Operator.EQ: "=", Operator.MIN: "≥", Operator.MAX: "≤"}[criterion.operator]
    value = format_value(criterion.value, language) if language == "pl" else str(criterion.value)
    if language == "en" and isinstance(criterion.value, bool):
        value = value.lower()
    unit = SEARCH_FIELDS[criterion.field].unit
    return f"{field_label(criterion.field, language)} {operator} {value}{f' {unit}' if unit else ''}"


def format_value(value: FilterValue | None, language: ReportLanguage = "en") -> str:
    if value is None:
        return localize(language, "unknown", "brak danych")
    if isinstance(value, bool):
        return localize(language, "yes", "tak") if value else localize(language, "no", "nie")
    if not isinstance(value, (int, float, Decimal)):
        return str(value)
    number = f"{value:,f}" if isinstance(value, Decimal) else f"{value:,}"
    return number.translate(_POLISH_NUMBER_FORMAT) if language == "pl" else number


def format_listing(listing: Listing, language: ReportLanguage) -> str:
    details = [listing.city]
    rooms = listing.fields.get("rooms")
    room_unit = localize(language, "room" if rooms == 1 else "rooms", "pok.")
    for field, unit in (("price_pln", "PLN"), ("square_meters", "m²"), ("rooms", room_unit)):
        value = listing.fields.get(field)
        if value is not None:
            details.append(f"{format_value(value, language)} {unit}")
    return " · ".join(details)


def format_scenario(number: int, language: ReportLanguage) -> str:
    return f"{localize(language, 'Scenario', 'Wariant')} {number}"


def criterion_changes(
    comparison: ScenarioComparison, language: ReportLanguage = "en",
) -> list[tuple[str, Criterion]]:
    baseline, scenario = comparison.baseline.criteria, comparison.scenario.criteria
    changes = []
    for removed, added, previous, current in (
        (
            localize(language, "Removed requirement", "Usunięto wymaganie"),
            localize(language, "Added requirement", "Dodano wymaganie"),
            baseline.hard_requirements, scenario.hard_requirements,
        ),
        (
            localize(language, "Removed preference", "Usunięto preferencję"),
            localize(language, "Added preference", "Dodano preferencję"),
            baseline.preferences, scenario.preferences,
        ),
    ):
        changes.extend((removed, criterion) for criterion in previous if criterion not in current)
        changes.extend((added, criterion) for criterion in current if criterion not in previous)
    return changes


def _render_search(result: SearchResult, language: ReportLanguage, baseline_fields: tuple[str, ...] = ()) -> str:
    tr = partial(localize, language)
    criteria = result.criteria
    cities = (
        ", ".join(criteria.cities) if criteria.cities is not None
        else tr("all covered cities", "wszystkie miasta w katalogu")
    )
    lines = [
        f"{tr('Historical listings', 'Oferty archiwalne')} · {criteria.observation_month:%Y-%m} · {cities}",
        f"{tr('Sort order', 'Kolejność sortowania')}  {format_sort_order(criteria.sort_order, language)}",
        f"{tr('Matches', 'Znaleziono')} {result.match_count} · {tr('Showing', 'Wyświetlono')} {len(result.shortlist)}",
    ]
    if not result.shortlist:
        return "\n".join((*lines, tr("No matching listings.", "Brak ofert spełniających kryteria.")))

    criteria_fields = (criterion.field for criterion in (*criteria.hard_requirements, *criteria.preferences))
    sort_fields = tuple(key.field for key in criteria.sort)
    fields = [
        field for field in dict.fromkeys((*criteria_fields, *baseline_fields, *sort_fields))
        if field in SEARCH_FIELDS and field not in LISTING_COLUMNS
    ]
    show_observation_id = "observation_id" in sort_fields
    headings = [
        tr("Offer", "Oferta"), tr("Source ID", "ID źródłowe"), tr("City", "Miasto"), tr("Month", "Miesiąc"),
        *(tr(*labels) for labels in LISTING_COLUMNS.values()),
    ]
    if show_observation_id:
        headings.append(tr("Observation ID", "ID obserwacji"))
    for field in fields:
        unit = SEARCH_FIELDS[field].unit
        label = field_label(field, language)
        headings.append(f"{label[0].upper()}{label[1:]}{f' ({unit})' if unit else ''}")
    show_preference_score = bool(criteria.preferences) or "preference_score" in sort_fields
    if show_preference_score:
        headings.append(tr("Preferences matched", "Spełnione preferencje"))

    rows = [headings]
    for number, listing in enumerate(result.shortlist, start=1):
        row = [
            str(number), listing.source_listing_id, listing.city, f"{listing.observation_month:%Y-%m}",
            *(format_value(listing.fields.get(field), language) for field in ("price_pln", "square_meters", "rooms")),
            format_value(listing.price_per_square_meter_pln, language),
        ]
        if show_observation_id:
            row.append(str(listing.observation_id))
        row.extend(format_value(listing.fields.get(field), language) for field in fields)
        if show_preference_score:
            row.append(f"{listing.preference_score}/{len(criteria.preferences)}")
        rows.append(row)

    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    lines.append(" | ".join(heading.ljust(width) for heading, width in zip(headings, widths, strict=True)).rstrip())
    lines.append("-+-".join("-" * width for width in widths))
    lines.extend(" | ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip() for row in rows[1:])
    return "\n".join(lines)


def render_report(evidence: ReportEvidence) -> str:
    language = evidence.language
    tr = partial(localize, language)
    sections = [_render_search(evidence.baseline, language)] if evidence.show_baseline else []
    for number, comparison in enumerate(evidence.comparisons, start=1):
        changes = criterion_changes(comparison, language)
        lines = [format_scenario(number, language)]
        lines.extend(f"{action}: {format_criterion(criterion, language)}" for action, criterion in changes)
        previous_sort = comparison.baseline.criteria.sort_order
        if previous_sort != comparison.scenario.criteria.sort_order:
            label = tr("Previous sort order", "Poprzednia kolejność sortowania")
            lines.append(f"{label}  {format_sort_order(previous_sort, language)}")
        elif not changes:
            lines.append(tr("Criteria unchanged.", "Kryteria bez zmian."))
        lines.append(
            f"{tr('Matches compared with confirmed search', 'Różnica względem zatwierdzonego wyszukiwania')}: "
            f"{comparison.match_delta:+d} "
            f"({comparison.baseline.match_count} → {comparison.scenario.match_count})"
        )
        for label, listings in (
            (tr("Added to shortlist", "Nowe oferty na liście"), comparison.added),
            (tr("Removed from shortlist", "Oferty, które wypadły z listy"), comparison.removed),
        ):
            if listings:
                lines.append(f"{label} ({len(listings)})")
                lines.extend(f"  - {format_listing(listing, language)}" for listing in listings)
        if not comparison.shortlist_changed:
            lines.append(tr("Shortlist unchanged.", "Lista ofert bez zmian."))
        elif not comparison.added and not comparison.removed:
            lines.append(tr("Shortlist order changed.", "Zmieniła się kolejność ofert na liście."))
        lines.append(_render_search(comparison.scenario, language, tuple(criterion.field for _, criterion in changes)))
        sections.append("\n".join(lines))
    return "\n\n".join(sections)
