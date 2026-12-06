"""Select and validate catalogue-backed explanations for a buyer's report."""

import json
from operator import eq, ge, le
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, ModelRetry, RunContext, ToolOutput
from pydantic_ai.models import Model

from listinglens.catalogue.search import Listing, SearchResult
from listinglens.preferences import SEARCH_FIELDS, FilterValue, Operator
from listinglens.reporting import (
    ReportEvidence,
    ReportLanguage,
    criterion_changes,
    format_criterion,
    format_listing,
    format_scenario,
    format_value,
    localize,
)


INSTRUCTIONS = """
Select up to six short, distinct highlights that help the buyer interpret the historical report.
Choose only from the provided evidence and use the exact section and observation IDs. Section 0 is
the confirmed results when present. Positive section numbers identify independent scenarios.
For criterion notes, use zero-based indexes within the section's requirements or preferences.
For trade-offs, compare two offers from the same section. The first offer must be better on the
advantage field and worse on the drawback field. Lower prices and higher area or room counts
qualify as advantages. Skip comparisons with unknown values. Prefer highlights tied to the buyer's
criteria, including unmet or unknown preferences when they matter. Prefer meaningful differences
in price, area, rooms or amenities over facts already obvious from the table. For scenario notes, include an
observation ID only for additions or removals. Keep highlights to what the evidence supports.
Return an empty notes list when there is nothing useful to highlight.
"""

_LISTINGS_PER_SECTION = 10
type TradeoffField = Literal["price_pln", "price_per_square_meter_pln", "square_meters", "rooms"]
_TRADEOFF_FIELDS = {
    "price_pln": (("a lower asking price", "niższą cenę"), ("a higher asking price", "wyższą cenę"), "PLN", True),
    "price_per_square_meter_pln": (
        ("a lower price per square metre", "niższą cenę za m²"),
        ("a higher price per square metre", "wyższą cenę za m²"),
        "PLN/m²", True,
    ),
    "square_meters": (("a smaller area", "mniejszą powierzchnię"), ("a larger area", "większą powierzchnię"), "m²", False),
    "rooms": (("fewer rooms", "mniej pokoi"), ("more rooms", "więcej pokoi"), "", False),
}
_REQUIREMENT_OPERATORS = {Operator.EQ: eq, Operator.MIN: ge, Operator.MAX: le}


class ReportNote(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    section: int = Field(ge=0)


class CriterionNote(ReportNote):
    kind: Literal["criterion"]
    observation_id: int = Field(gt=0)
    group: Literal["requirement", "preference"]
    criterion_index: int = Field(ge=0)
    outcome: Literal["satisfied", "unsatisfied", "unknown"]


class TradeoffNote(ReportNote):
    kind: Literal["tradeoff"]
    observation_id: int = Field(gt=0)
    compared_to_id: int = Field(gt=0)
    advantage: TradeoffField
    drawback: TradeoffField


class ScenarioNote(ReportNote):
    kind: Literal["scenario"]
    change: Literal["match_count", "added", "removed", "reordered", "unchanged"]
    observation_id: int | None = Field(default=None, gt=0)


class ReportNotes(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    notes: list[Annotated[CriterionNote | TradeoffNote | ScenarioNote, Field(discriminator="kind")]] = Field(max_length=6)


def _prompt_evidence(evidence: ReportEvidence) -> str:
    sections = []
    for section, result in evidence.sections().items():
        requirements, preferences = result.criteria.hard_requirements, result.criteria.preferences
        fields = dict.fromkeys((*_TRADEOFF_FIELDS, *(criterion.field for criterion in (*requirements, *preferences))))
        sections.append({
            "section": section,
            "match_count": result.match_count,
            "requirements": [criterion.model_dump(mode="json") for criterion in requirements],
            "preferences": [criterion.model_dump(mode="json") for criterion in preferences],
            "listings": [
                {
                    "observation_id": listing.observation_id,
                    "fields": {field: _listing_value(listing, field) for field in fields},
                    "preference_matches": listing.preference_matches,
                }
                for listing in result.shortlist[:_LISTINGS_PER_SECTION]
            ],
        })
    scenarios = [
        {
            "section": section,
            "criteria_changes": [(action, criterion.model_dump(mode="json")) for action, criterion in criterion_changes(comparison)],
            "match_delta": comparison.match_delta,
            "added": [listing.observation_id for listing in comparison.added],
            "removed": [listing.observation_id for listing in comparison.removed],
            "shortlist_changed": comparison.shortlist_changed,
        }
        for section, comparison in enumerate(evidence.comparisons, start=1)
    ]
    return json.dumps({
        "confirmed_criteria": evidence.baseline.criteria.model_dump(mode="json"),
        "confirmed_match_count": evidence.baseline.match_count,
        "sections": sections,
        "scenarios": scenarios,
    }, ensure_ascii=False, default=str)


def _listing_value(listing: Listing, field: str) -> FilterValue | None:
    if field == "price_per_square_meter_pln":
        return listing.price_per_square_meter_pln
    return listing.fields.get(field)


def _render_criterion(note: CriterionNote, listing: Listing, result: SearchResult, language: ReportLanguage) -> str:
    criteria = result.criteria.hard_requirements if note.group == "requirement" else result.criteria.preferences
    if note.criterion_index >= len(criteria):
        raise ValueError("The criterion index is outside the chosen group in this section.")
    criterion = criteria[note.criterion_index]
    value = listing.fields.get(criterion.field)
    if note.group == "requirement":
        match = value is not None and _REQUIREMENT_OPERATORS[criterion.operator](value, criterion.value)
        if not match or note.outcome != "satisfied":
            raise ValueError("The listing evidence must satisfy the cited requirement.")
    else:
        match = listing.preference_matches[note.criterion_index]
        expected = {True: "satisfied", False: "unsatisfied", None: "unknown"}[match]
        if note.outcome != expected or (value is None) != (match is None):
            raise ValueError("The preference outcome differs from the listing evidence.")

    offer = format_listing(listing, language)
    label = format_criterion(criterion, language)
    if value is None:
        return localize(
            language,
            f"The offer ({offer}) has unknown data for the preference {label}.",
            f"W ofercie ({offer}) brakuje danych potrzebnych do oceny preferencji „{label}”.",
        )
    unit = SEARCH_FIELDS[criterion.field].unit
    value_label = f"{format_value(value, language)}{f' {unit}' if unit else ''}"
    verb = localize(language, "meets", "spełnia") if match else localize(language, "does not meet", "nie spełnia")
    polish_group = {"requirement": ("wymaganie", "wymagania"), "preference": ("preferencję", "preferencji")}
    group = polish_group[note.group][0 if match else 1]
    return localize(
        language,
        f"The offer ({offer}) {verb} the {note.group} {label} (recorded value {value_label}).",
        f"Oferta ({offer}) {verb} {group} „{label}” (wartość w katalogu: {value_label}).",
    )


def _render_tradeoff(note: TradeoffNote, first: Listing, second: Listing, language: ReportLanguage) -> str:
    differences = []
    for field, advantage in ((note.advantage, True), (note.drawback, False)):
        lower_labels, higher_labels, unit, lower_is_better = _TRADEOFF_FIELDS[field]
        lower = lower_is_better == advantage
        left, right = _listing_value(first, field), _listing_value(second, field)
        if left is None or right is None or not (left < right if lower else left > right):
            raise ValueError("The direction of the trade-off is unsupported by the listing values.")
        label = localize(language, *(lower_labels if lower else higher_labels))
        versus = localize(language, "vs", "wobec")
        values = f"{format_value(left, language)} {versus} {format_value(right, language)}"
        differences.append(f"{label} ({values}{f' {unit}' if unit else ''})")
    first_offer, second_offer = format_listing(first, language), format_listing(second, language)
    return localize(
        language,
        f"The offer ({first_offer}) has {differences[0]} and {differences[1]} compared with the offer ({second_offer}).",
        f"Oferta ({first_offer}) ma {differences[0]} i {differences[1]} w porównaniu z ofertą ({second_offer}).",
    )


def _render_scenario(note: ScenarioNote, evidence: ReportEvidence) -> str:
    language = evidence.language
    if not 1 <= note.section <= len(evidence.comparisons):
        raise ValueError("A scenario note must refer to a scenario in this report.")
    comparison = evidence.comparisons[note.section - 1]
    if note.change in {"added", "removed"}:
        listings = comparison.added if note.change == "added" else comparison.removed
        listing = next((listing for listing in listings if listing.observation_id == note.observation_id), None)
        if listing is None:
            raise ValueError("The observation ID is absent from the specified shortlist change.")
        offer = format_listing(listing, language)
        if note.change == "added":
            return localize(language, f"New offer on the shortlist ({offer}).", f"Nowa oferta na liście ({offer}).")
        return localize(language, f"Offer removed from the shortlist ({offer}).", f"Oferta wypada z listy ({offer}).")

    if note.observation_id is not None:
        raise ValueError("Only added or removed notes may cite an observation ID.")
    if note.change == "match_count":
        previous, current = comparison.baseline.match_count, comparison.scenario.match_count
        delta = comparison.match_delta
        return localize(
            language,
            f"Match count changes by {delta:+d}, from {previous} to {current}.",
            f"Liczba pasujących ofert zmienia się o {delta:+d}, z {previous} na {current}.",
        )
    if note.change == "reordered" and comparison.shortlist_changed and not (comparison.added or comparison.removed):
        return localize(language, "The same offers appear in a different order.", "Te same oferty są w innej kolejności.")
    if note.change == "unchanged" and not comparison.shortlist_changed:
        return localize(language, "The shortlist stays the same, including its order.", "Lista ofert i ich kolejność są bez zmian.")
    raise ValueError("The stated shortlist change differs from the computed comparison.")


def render_explanations(evidence: ReportEvidence, report: ReportNotes) -> tuple[str, ...]:
    """Resolve every reference and return the validated text for each note."""
    language = evidence.language
    sections = evidence.sections()
    listings = {
        section: {listing.observation_id: listing for listing in result.shortlist[:_LISTINGS_PER_SECTION]}
        for section, result in sections.items()
    }
    lines = []
    for note in report.notes:
        if isinstance(note, ScenarioNote):
            line = _render_scenario(note, evidence)
        else:
            shortlist = listings.get(note.section, {})
            listing = shortlist.get(note.observation_id)
            if listing is None:
                raise ValueError("The observation ID is unavailable in the specified section.")
            if isinstance(note, CriterionNote):
                line = _render_criterion(note, listing, sections[note.section], language)
            else:
                other = shortlist.get(note.compared_to_id)
                if other is None:
                    raise ValueError("Both observations in a trade-off must be available in the same section.")
                line = _render_tradeoff(note, listing, other, language)
        label = format_scenario(note.section, language) if note.section else localize(
            language, "Confirmed search", "Zatwierdzone wyszukiwanie",
        )
        lines.append(f"{label}: {line}")
    if len(set(lines)) != len(lines):
        raise ValueError("Each highlight must be distinct.")
    return tuple(lines)


def create_reporting_agent(model: Model) -> Agent[ReportEvidence, ReportNotes]:
    agent: Agent[ReportEvidence, ReportNotes] = Agent(
        model,
        deps_type=ReportEvidence,
        output_type=ToolOutput(ReportNotes, name="report_highlights"),
        instructions=INSTRUCTIONS,
        retries=1,
    )

    @agent.instructions
    def report_evidence(ctx: RunContext[ReportEvidence]) -> str:
        return f"Computed report evidence\n{_prompt_evidence(ctx.deps)}"

    @agent.output_validator
    def validate_report(ctx: RunContext[ReportEvidence], output: ReportNotes) -> ReportNotes:
        try:
            render_explanations(ctx.deps, output)
        except ValueError as error:
            raise ModelRetry(str(error)) from error
        return output

    return agent
