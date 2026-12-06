"""Interpret buyer messages as catalogue-backed search criteria or a question."""

import json

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_ai import Agent, ModelRetry, RunContext, ToolOutput
from pydantic_ai.models import Model

from listinglens.preferences import CriteriaError, SearchCriteria, SearchOptions, validate_search_criteria
from listinglens.reporting import ReportLanguage


INSTRUCTIONS = """
Interpret the buyer's request for a historical apartment sale search. Return either a complete criteria
proposal for review or one concise clarification question in the buyer's language. Confirmation happens
in the CLI. You have catalogue metadata only. Never claim to have searched or found listings.

Set report_language to "pl" for a request written in Polish and "en" for a request written in English.
If the buyer names a supported report language, use that language. Use the current report language
for an ambiguous reply made up of only numbers, city names or other language-neutral details.

Select one covered observation month using YYYY-MM-01 and the requested covered city or cities. Use
null for cities only when the buyer explicitly selects all covered cities. Ask for the city selection
or month if missing. If the buyer asks for the latest available snapshot, use the latest covered month
for their selected cities. If coverage is missing, explain the issue and ask them to choose from the
available cities or months. Never substitute a different city or month on your own.

Put mandatory filters in hard_requirements and optional ranking signals in preferences. Use only the
listed fields, units, labels and operators. The min and max operators are inclusive. Use numeric values
in the listed units and true or false for amenities. Ask about ambiguous units, thresholds or priorities
that could change eligibility or ranking. If a requested filter is unavailable or cannot be expressed
by the supported operators, explain the limitation and ask how to proceed. Preserve explicit buyer
requirements until the buyer changes or removes them. Use the catalogue's default limit unless asked.

Set sort to an array of the requested fields and directions in priority order. For example, for
"largest first, then closest to a school", use square_meters descending, then school_distance_km
ascending. A budget ceiling is a hard price_pln maximum. Use an empty array for the default ranking.
The search always ranks by the number of matched preferences descending before applying sort, so
leave that automatic key out of the array. Keep the current sort order when revising other criteria.

Use the conversation to understand replies and revisions. When revising a proposal, carry forward its
unchanged criteria. Emit the full criteria again so the buyer can review every filter before confirming.
"""


class Clarification(BaseModel):
    """One question for the buyer before proposing criteria."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", str_strip_whitespace=True)

    question: str = Field(min_length=1, max_length=500)
    report_language: ReportLanguage | None = None

    @field_validator("question")
    @classmethod
    def validate_question(cls, question: str) -> str:
        if not question.isprintable():
            raise ValueError("Write the question on one line using printable characters.")
        return question


class SearchProposal(SearchCriteria):
    """Search criteria with presentation metadata for the CLI."""

    report_language: ReportLanguage | None = Field(default=None, exclude=True)


type Proposal = SearchProposal | Clarification


def create_proposal_agent(model: Model) -> Agent[SearchOptions, Proposal]:
    agent: Agent[SearchOptions, Proposal] = Agent(
        model,
        deps_type=SearchOptions,
        output_type=[
            ToolOutput(SearchProposal, name="propose_criteria"),
            ToolOutput(Clarification, name="ask_clarification"),
        ],
        instructions=INSTRUCTIONS,
        retries=2,
    )

    @agent.instructions
    def catalogue_options(ctx: RunContext[SearchOptions]) -> str:
        return f"Available catalogue options\n{json.dumps(ctx.deps, ensure_ascii=False)}"

    @agent.output_validator
    def validate_proposal(ctx: RunContext[SearchOptions], output: Proposal) -> Proposal:
        if isinstance(output, Clarification):
            return output
        try:
            return validate_search_criteria(output, ctx.deps)
        except CriteriaError as error:
            raise ModelRetry(f"{error} Ask the buyer how to proceed when their selection is unavailable.") from error

    return agent
