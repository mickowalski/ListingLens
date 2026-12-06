"""Command-line entry point for the historical catalogue."""

import argparse
import csv
import os
import sys
from collections.abc import Callable
from pathlib import Path

import psycopg
import pydantic_ai
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, AgentRunResult, UsageLimits
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.messages import ModelMessage

from listinglens.analysis_agent import AnalysisDependencies, AnalysisOutput, ReviseBaseline, create_analysis_agent
from listinglens.catalogue import initialize_catalogue
from listinglens.catalogue.search import ScenarioComparison, SearchResult, search_catalogue
from listinglens.models import ModelConfigurationError, configured_model
from listinglens.preferences import Criterion, Operator, SearchCriteria, SearchOptions, get_search_options
from listinglens.proposal_agent import Clarification, Proposal, create_proposal_agent


class AnalysisSession(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    run: Callable[..., AgentRunResult[AnalysisOutput]]
    search: Callable[[SearchCriteria], SearchResult]
    baseline: SearchResult | None = None
    history: list[ModelMessage] = Field(default_factory=list)


def _format_criterion(criterion: Criterion, options: SearchOptions) -> str:
    label = criterion.field.removesuffix("_pln").removesuffix("_km").replace("_", " ")
    operator = {Operator.EQ: "=", Operator.MIN: "≥", Operator.MAX: "≤"}[criterion.operator]
    value = str(criterion.value).lower() if isinstance(criterion.value, bool) else str(criterion.value)
    unit = options["fields"][criterion.field]["unit"]
    return f"{label} {operator} {value}{f' {unit}' if unit else ''}"


def _show_proposal(criteria: SearchCriteria, options: SearchOptions) -> None:
    print("\nProposed search criteria")
    print(f"Observation month  {criteria.observation_month:%Y-%m}")
    cities = ", ".join(criteria.cities) if criteria.cities is not None else "all covered cities"
    print(f"Cities  {cities}")
    for label, criteria_group in (("Hard requirements", criteria.hard_requirements), ("Preferences", criteria.preferences)):
        print(label)
        for criterion in criteria_group:
            print(f"  - {_format_criterion(criterion, options)}")
        if not criteria_group:
            print("  None")
    print(f"Result limit  {criteria.limit}")
    print("Type 'confirm' to accept these criteria or describe a correction.")


def _show_search(
    result: SearchResult, options: SearchOptions, evidence_fields: tuple[str, ...] = ()
) -> None:
    criteria = result.criteria
    cities = ", ".join(criteria.cities) if criteria.cities is not None else "all covered cities"
    print(f"Historical listings · {criteria.observation_month:%Y-%m} · {cities}")
    print(f"Matches: {result.match_count} · Showing: {len(result.shortlist)}")
    if not result.shortlist:
        print("No matching listings.")
        return

    criteria_fields = (criterion.field for criterion in (*criteria.hard_requirements, *criteria.preferences))
    fields = tuple(dict.fromkeys((*criteria_fields, *evidence_fields)))
    for listing in result.shortlist:
        values = listing.fields
        print(
            f"  #{listing.observation_id} ({listing.source_listing_id}) · {listing.city} · "
            f"{values['price_pln']:,} PLN · {values['square_meters']} m² · {values['rooms']} rooms · "
            f"{listing.price_per_square_meter_pln} PLN/m²"
        )
        details = []
        for name in fields:
            if name in {"price_pln", "square_meters", "rooms"}:
                continue
            value = values[name]
            label = name.removesuffix("_km").replace("_", " ")
            unit = options["fields"][name]["unit"]
            detail = "unknown" if value is None else str(value).lower() if isinstance(value, bool) else str(value)
            details.append(f"{label}: {detail}{f' {unit}' if unit and value is not None else ''}")
        if criteria.preferences:
            details.append(f"preferences matched: {listing.preference_score}/{len(criteria.preferences)}")
        if details:
            print(f"    {' · '.join(details)}")


def _show_comparison(comparison: ScenarioComparison, options: SearchOptions, number: int) -> None:
    baseline = comparison.baseline.criteria
    scenario = comparison.scenario.criteria
    print(f"\nScenario {number}")
    for label, previous, current in (
        ("requirement", baseline.hard_requirements, scenario.hard_requirements),
        ("preference", baseline.preferences, scenario.preferences),
    ):
        for action, old, new in (("Removed", current, previous), ("Added", previous, current)):
            for criterion in new:
                if criterion not in old:
                    print(f"{action} {label}: {_format_criterion(criterion, options)}")
    if scenario == baseline:
        print("Criteria unchanged.")
    delta = comparison.match_delta
    print(f"Matches compared with confirmed search: {delta:+d}")
    if comparison.shortlist_changed:
        added, removed = comparison.added, comparison.removed
        for label, listings in (("Added to shortlist", added), ("Removed from shortlist", removed)):
            if listings:
                print(f"{label}: {', '.join(f'#{listing.observation_id}' for listing in listings)}")
        if not added and not removed:
            print("Shortlist order changed.")
    else:
        print("Shortlist unchanged.")
    baseline_fields = tuple(criterion.field for criterion in (*baseline.hard_requirements, *baseline.preferences))
    _show_search(comparison.scenario, options, evidence_fields=baseline_fields)


def run_proposal_session(
    agent: Agent[SearchOptions, Proposal],
    options: SearchOptions,
    analysis: AnalysisSession | None = None,
) -> None:
    print("Welcome to ListingLens. Describe the apartment you want to find in the historical catalogue.")
    print("Type 'exit' to quit.")
    history: list[ModelMessage] = []
    pending: SearchCriteria | None = None
    confirmed: SearchCriteria | None = None
    revising = False
    while True:
        try:
            message = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        command = message.casefold()
        if command in {"exit", "quit"}:
            return
        if not message:
            continue
        if revising and command in {"cancel", "anuluj"}:
            pending, revising = None, False
            history = []
            print("Revision cancelled. The confirmed criteria are active.")
            continue
        try:
            if command in {"confirm", "potwierdź", "potwierdz"}:
                if pending is None:
                    print("There is no proposal ready to confirm.")
                    continue
                if analysis is not None:
                    analysis.baseline = analysis.search(pending)
                    analysis.history.clear()
                    history.clear()
                confirmed, pending, revising = pending, None, False
                print("Criteria confirmed for this session. Describe a change to revise them.")
                if analysis is not None:
                    _show_search(analysis.baseline, options)
                continue

            if analysis is not None and analysis.baseline is not None and not revising:
                deps = AnalysisDependencies(options=options, baseline=analysis.baseline, search=analysis.search)
                follow_up = analysis.run(
                    message,
                    deps=deps,
                    message_history=analysis.history,
                    usage_limits=UsageLimits(request_limit=8, tool_calls_limit=6),
                    timeout=45,
                )
                analysis.history = follow_up.all_messages()
                if isinstance(follow_up.output, Clarification):
                    print(follow_up.output.question)
                    continue
                if not isinstance(follow_up.output, ReviseBaseline):
                    if deps.show_baseline:
                        _show_search(deps.baseline, options)
                    for number, comparison in enumerate(deps.comparisons, start=1):
                        _show_comparison(comparison, options, number)
                    continue
                revising = True
                message = follow_up.output.request

            pending = None
            instructions = None
            if confirmed is not None:
                instructions = f"The buyer's confirmed criteria for this session\n{confirmed.model_dump_json()}"
            result = agent.run_sync(message, deps=options, message_history=history, instructions=instructions, timeout=45)
        except KeyboardInterrupt:
            print()
            return
        except psycopg.Error as error:
            print(f"Catalogue search failed ({type(error).__name__}). You can retry.", file=sys.stderr)
            continue
        except TimeoutError:
            print("The model request timed out. Please try again.", file=sys.stderr)
            continue
        except UnexpectedModelBehavior:
            print("The model did not return valid search criteria. Please revise the request and try again.", file=sys.stderr)
            continue
        except ModelHTTPError as error:
            if error.status_code in {401, 403}:
                print("Model access was denied. Check the provider credentials and model permissions.", file=sys.stderr)
            else:
                print("The model request failed. Check the model name and provider settings.", file=sys.stderr)
            continue
        except AgentRunError:
            print("The model request failed. Check the provider connection, then try again.", file=sys.stderr)
            continue

        history = result.all_messages()
        if isinstance(result.output, Clarification):
            print(result.output.question)
        else:
            pending = result.output
            _show_proposal(pending, options)
            if revising:
                print("Type 'cancel' to return to the confirmed search.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Explore historical apartment listings.")
    parser.add_argument(
        "--init-catalogue",
        action="store_true",
        help="Initialize the catalogue and exit.",
    )
    args = parser.parse_args()
    try:
        model = None if args.init_catalogue else configured_model()
    except ModelConfigurationError as error:
        print(error, file=sys.stderr)
        return 1

    connection_settings = {
        "host": os.environ.get("DB_HOST", "localhost"),
        "port": os.environ.get("DB_PORT", "5432"),
        "dbname": os.environ.get("DB_NAME", "listinglens"),
        "user": os.environ.get("DB_USER", "listinglens"),
        "password": os.environ.get("DB_PASSWORD", ""),
        "connect_timeout": 10,
    }
    if os.environ.get("DB_SSLMODE"):
        connection_settings["sslmode"] = os.environ["DB_SSLMODE"]
    csv_dir = Path(os.environ.get("LISTINGLENS_CSV_DIR", "data/archive"))

    try:
        with psycopg.connect(**connection_settings) as connection:
            result = initialize_catalogue(connection, csv_dir)
            options = get_search_options(connection) if model is not None else None
    except psycopg.Error as error:
        print(f"Database error ({type(error).__name__}). Check database settings and connectivity.", file=sys.stderr)
        return 1
    except (OSError, ValueError, csv.Error) as error:
        print(f"Catalogue initialization failed: {error}", file=sys.stderr)
        return 1

    if result.already_initialized:
        print(f"Catalogue ready. {result.imported:,} observations were imported previously.")
    else:
        print(f"Import complete. Imported {result.imported:,} observations; "
              f"duplicates: {result.duplicates:,}; rejected: {result.rejected:,}.")
        for stat in result.stats:
            print(
                f"{stat['month'][:7]} {stat['city']}: "
                f"imported {stat['imported']}, duplicates {stat['duplicates']}, "
                f"rejected {stat['rejected']}"
            )
            for reason, count in stat["reasons"].items():
                print(f"  {reason}: {count}")

    if model is not None and options is not None:
        def search(criteria: SearchCriteria) -> SearchResult:
            with psycopg.connect(**connection_settings, autocommit=True) as connection:
                return search_catalogue(connection, criteria)

        pydantic_ai.BANNER_ENABLED = False
        analysis_agent = create_analysis_agent(model)
        analysis = AnalysisSession(run=analysis_agent.run_sync, search=search)
        run_proposal_session(create_proposal_agent(model), options, analysis)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
