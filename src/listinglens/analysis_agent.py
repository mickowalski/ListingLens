"""Select read-only catalogue tools for follow-ups on a confirmed search."""

import json
from collections.abc import Callable
from decimal import Decimal, localcontext

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator
from pydantic_ai import Agent, ModelRetry, RunContext, ToolOutput
from pydantic_ai.models import Model

from listinglens.catalogue.importer import NUMERIC_MAX_INTEGER_DIGITS, NUMERIC_MAX_SCALE
from listinglens.catalogue.search import ScenarioComparison, SearchResult
from listinglens.preferences import (
    CriteriaError,
    Criterion,
    Operator,
    SearchCriteria,
    SearchOptions,
    SortOrders,
    validate_search_criteria,
)
from listinglens.proposal_agent import Clarification
from listinglens.reporting import ReportLanguage


INSTRUCTIONS = """
Help the buyer explore their confirmed search. Use their language when asking a question.
Set report_language to "pl" for a message written in Polish and "en" for a message written in English.
If the buyer names a supported report language, use that language. Keep the current report language
if the latest reply is ambiguous about the language.

Before acting on a requested criteria change, determine whether the buyer wants to compare a one-off
variant or update their confirmed criteria for the rest of the session. A bare request such as
"Raise the budget by PLN 50,000" can mean either. If the intent is unclear, return ask_clarification
before using any catalogue tool. Ask one question in the buyer's language that names the requested
edit and offers both choices. For example, "Should I compare a scenario with a budget PLN 50,000
higher, or use the higher budget for the rest of the session?" Use the original edit and the buyer's
answer together on the next turn.
Also ask for clarification before using tools if the requested edit itself is ambiguous.

Call search_confirmed when the buyer wants the confirmed shortlist again. For an explicit hypothetical
request, call compare_scenario for each variant, then finish_analysis to display the tool results.
Include only comparisons the buyer requests in the current turn. Use earlier turns to interpret it.
Each variant is relative to the same confirmed baseline. Carry forward earlier hypothetical edits only
when the buyer asks to build on that variant. Preserve the month, cities, and limit in all comparisons.

Use revise_baseline when the buyer explicitly wants to update the confirmed search for the rest of
the session or requests a new search scope. Send the preferences agent a standalone description of
the requested edits in the buyer's language. The buyer will review and confirm the draft.

Change only criteria the buyer explicitly asks to change. To remove an existing criterion, pass the
exact criterion from the confirmed baseline. To replace it, remove it and add the new criterion.
To make a requirement optional, remove it from hard requirements and add it as a preference.
For a relative budget change, pass budget_delta_pln and let the tool calculate the new ceiling.
For a one-off request to view offers in a different order, call compare_scenario with sort and retain the
confirmed filters unless the buyer asks to change them. Pass the full array of sort keys in priority
order, each with a field and direction. For "largest first, then closest to a school", use square_meters
descending, then school_distance_km ascending. The search automatically ranks by the number of
matched preferences descending first. Omit sort to keep the confirmed order or pass an empty array
to restore the default ranking.
Never use terminal output to invent listing facts or calculate totals. Finish only after the tools
have supplied all requested evidence, or return a clarification or revision without a tool call.
"""

_CRITERIA_ARGUMENT = TypeAdapter(tuple[Criterion, ...])


class Scenario(BaseModel):
    """Explicit changes to apply to the confirmed criteria for a single hypothetical comparison."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    remove_requirements: tuple[Criterion, ...] = ()
    add_requirements: tuple[Criterion, ...] = ()
    remove_preferences: tuple[Criterion, ...] = ()
    add_preferences: tuple[Criterion, ...] = ()
    budget_delta_pln: int = Field(default=0, ge=-(2**63), le=2**63 - 1)
    sort: SortOrders = Field(default=(), description="Sort keys in priority order. Omit to keep the confirmed sort or pass an empty array to reset it.")

    @field_validator("remove_requirements", "add_requirements", "remove_preferences", "add_preferences", mode="before")
    @classmethod
    def parse_tool_array(cls, value: object) -> object:
        # A single-model tool can receive decoded JSON from Pydantic AI. Restore
        # JSON validation for arrays and the decimal strings in saved criteria.
        if isinstance(value, list):
            return _CRITERIA_ARGUMENT.validate_json(json.dumps(value))
        return value


class AnalysisComplete(BaseModel):
    """Display the evidence obtained by the analysis tools."""

    model_config = ConfigDict(extra="forbid")

    report_language: ReportLanguage | None = None


class ReviseBaseline(BaseModel):
    """Send an explicit request for a new baseline to the preferences agent."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    request: str = Field(min_length=1, max_length=1200)
    report_language: ReportLanguage | None = None


type AnalysisOutput = AnalysisComplete | Clarification | ReviseBaseline


class AnalysisDependencies(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    options: SearchOptions
    baseline: SearchResult
    search: Callable[[SearchCriteria], SearchResult]
    show_baseline: bool = False
    comparisons: list[ScenarioComparison] = Field(default_factory=list)


def _edit_criteria(
    confirmed: tuple[Criterion, ...], remove: tuple[Criterion, ...], add: tuple[Criterion, ...]
) -> tuple[Criterion, ...]:
    if any(criterion not in confirmed for criterion in remove):
        raise CriteriaError("Remove only exact criteria from the confirmed list being edited.")
    unchanged = tuple(criterion for criterion in confirmed if criterion not in remove)
    return tuple(dict.fromkeys((*unchanged, *add)))


def _apply_scenario(baseline: SearchCriteria, scenario: Scenario, options: SearchOptions) -> SearchCriteria:
    requirements = _edit_criteria(baseline.hard_requirements, scenario.remove_requirements, scenario.add_requirements)
    if scenario.budget_delta_pln:
        ceilings = [
            criterion for criterion in baseline.hard_requirements
            if criterion.field == "price_pln" and criterion.operator is Operator.MAX
        ]
        edits = (*scenario.remove_requirements, *scenario.add_requirements)
        if len(ceilings) != 1 or any(criterion.field == "price_pln" for criterion in edits):
            raise CriteriaError("A relative budget change requires one confirmed ceiling and no other price edits.")
        ceiling = ceilings[0]
        with localcontext() as context:
            context.prec = NUMERIC_MAX_INTEGER_DIGITS + NUMERIC_MAX_SCALE + 1
            budget = Decimal(ceiling.value) + scenario.budget_delta_pln
        if budget < 0:
            raise CriteriaError("The new budget ceiling must be nonnegative.")
        adjusted = Criterion(field="price_pln", operator=Operator.MAX, value=budget)
        requirements = tuple(adjusted if criterion == ceiling else criterion for criterion in requirements)

    criteria = baseline.model_copy(update={
        "hard_requirements": requirements,
        "preferences": _edit_criteria(baseline.preferences, scenario.remove_preferences, scenario.add_preferences),
        "sort": scenario.sort if "sort" in scenario.model_fields_set else baseline.sort,
    })
    return validate_search_criteria(criteria, options)


def create_analysis_agent(model: Model) -> Agent[AnalysisDependencies, AnalysisOutput]:
    agent: Agent[AnalysisDependencies, AnalysisOutput] = Agent(
        model,
        deps_type=AnalysisDependencies,
        output_type=[
            ToolOutput(AnalysisComplete, name="finish_analysis"),
            ToolOutput(Clarification, name="ask_clarification"),
            ToolOutput(ReviseBaseline, name="revise_baseline"),
        ],
        instructions=INSTRUCTIONS,
        retries=2,
    )

    @agent.instructions
    def confirmed_scope(ctx: RunContext[AnalysisDependencies]) -> str:
        return (
            f"Confirmed baseline\n{ctx.deps.baseline.criteria.model_dump_json()}\n"
            f"Catalogue options\n{json.dumps(ctx.deps.options, ensure_ascii=False)}"
        )

    @agent.tool
    def search_confirmed(ctx: RunContext[AnalysisDependencies]) -> dict:
        """Return the matching count and shortlist IDs for the confirmed criteria."""
        ctx.deps.show_baseline = True
        return {
            "match_count": ctx.deps.baseline.match_count,
            "shortlist_ids": [listing.observation_id for listing in ctx.deps.baseline.shortlist],
        }

    @agent.tool(sequential=True)
    def compare_scenario(ctx: RunContext[AnalysisDependencies], scenario: Scenario) -> dict:
        """Compare a hypothetical criteria change with the confirmed baseline."""
        baseline = ctx.deps.baseline
        try:
            criteria = _apply_scenario(baseline.criteria, scenario, ctx.deps.options)
        except (CriteriaError, ValidationError) as error:
            raise ModelRetry(f"Invalid scenario. {error} Correct it or ask the buyer for clarification.") from error

        result = baseline if criteria == baseline.criteria else ctx.deps.search(criteria)
        comparison = ScenarioComparison(baseline=baseline, scenario=result)
        ctx.deps.comparisons.append(comparison)
        return {
            "criteria": criteria.model_dump(mode="json"),
            "match_count": result.match_count,
            "match_delta": comparison.match_delta,
            "shortlist_ids": [listing.observation_id for listing in result.shortlist],
            "added_ids": [listing.observation_id for listing in comparison.added],
            "removed_ids": [listing.observation_id for listing in comparison.removed],
        }

    @agent.output_validator
    def validate_output(ctx: RunContext[AnalysisDependencies], output: AnalysisOutput) -> AnalysisOutput:
        has_evidence = ctx.deps.show_baseline or bool(ctx.deps.comparisons)
        if isinstance(output, AnalysisComplete) and not has_evidence:
            raise ModelRetry("Call an analysis tool before finishing.")
        if has_evidence and not isinstance(output, AnalysisComplete):
            raise ModelRetry("Finish the analysis to display the results already obtained.")
        return output

    return agent
