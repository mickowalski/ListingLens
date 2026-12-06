"""Command-line entry point for the historical catalogue."""

import argparse
import csv
import os
import sys
from collections.abc import Callable
from pathlib import Path

import psycopg
import pydantic_ai
from pydantic import BaseModel, ConfigDict
from pydantic_ai import Agent, AgentRunResult, UsageLimits
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.messages import ModelMessage

from listinglens.analysis_agent import AnalysisDependencies, AnalysisOutput, ReviseBaseline, create_analysis_agent
from listinglens.catalogue import initialize_catalogue
from listinglens.catalogue.search import SearchResult, search_catalogue
from listinglens.models import ModelConfigurationError, configured_model
from listinglens.preferences import SearchCriteria, SearchOptions, get_search_options
from listinglens.proposal_agent import Clarification, Proposal, create_proposal_agent
from listinglens.reporting import ReportEvidence, format_criterion, format_sort_order, render_report
from listinglens.reporting_agent import ReportNotes, create_reporting_agent, render_explanations


class AnalysisSession(BaseModel):
    """Analysis operations available to a CLI session."""

    model_config = ConfigDict(strict=True, extra="forbid")

    run: Callable[..., AgentRunResult[AnalysisOutput]]
    search: Callable[[SearchCriteria], SearchResult]


def _show_proposal(criteria: SearchCriteria) -> None:
    print("\nProposed search criteria")
    print(f"Observation month  {criteria.observation_month:%Y-%m}")
    cities = ", ".join(criteria.cities) if criteria.cities is not None else "all covered cities"
    print(f"Cities  {cities}")
    for label, criteria_group in (("Hard requirements", criteria.hard_requirements), ("Preferences", criteria.preferences)):
        print(label)
        for criterion in criteria_group:
            print(f"  - {format_criterion(criterion)}")
        if not criteria_group:
            print("  None")
    print(f"Sort order  {format_sort_order(criteria.sort)}")
    print(f"Result limit  {criteria.limit}")
    print("Type 'confirm' to accept these criteria or describe a correction.")


def _report_highlights(evidence: ReportEvidence, reporter: Agent[ReportEvidence, ReportNotes] | None) -> str:
    if reporter is None or not (
        evidence.baseline.shortlist or any(comparison.scenario.shortlist for comparison in evidence.comparisons)
    ):
        return ""
    try:
        report = reporter.run_sync(
            "Select highlights from the computed report.",
            deps=evidence,
            usage_limits=UsageLimits(request_limit=2),
            timeout=15,
        )
    except (AgentRunError, TimeoutError):
        print("Report explanations are unavailable.", file=sys.stderr)
        return ""
    lines = render_explanations(evidence, report.output)
    if not lines:
        return ""
    return "\n".join(("Report highlights", *(f"  - {line}" for line in lines)))


def run_proposal_session(
    agent: Agent[SearchOptions, Proposal],
    options: SearchOptions,
    analysis: AnalysisSession | None = None,
    reporter: Agent[ReportEvidence, ReportNotes] | None = None,
) -> None:
    print("Welcome to ListingLens. Describe the apartment you want to find in the historical catalogue.")
    print("Type 'exit' to quit.")
    history: list[ModelMessage] = []
    analysis_history: list[ModelMessage] = []
    baseline: SearchResult | None = None
    pending: SearchCriteria | None = None
    confirmed: SearchCriteria | None = None
    revising = False
    last_report: str | None = None

    def show_report(evidence: ReportEvidence) -> None:
        nonlocal last_report
        last_report = render_report(evidence)
        print(last_report, flush=True)
        highlights = _report_highlights(evidence, reporter)
        if highlights:
            print(f"\n{highlights}")
            last_report = f"{last_report}\n\n{highlights}"

    while True:
        try:
            message = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        command = message.casefold()
        if command in {"exit", "quit"}:
            break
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
                    baseline = analysis.search(pending)
                    analysis_history.clear()
                    history.clear()
                confirmed, pending, revising = pending, None, False
                print("Criteria confirmed for this session. Describe a change to revise them.")
                if baseline is not None:
                    show_report(ReportEvidence(baseline))
                continue

            if analysis is not None and baseline is not None and not revising:
                deps = AnalysisDependencies(options=options, baseline=baseline, search=analysis.search)
                follow_up = analysis.run(
                    message,
                    deps=deps,
                    message_history=analysis_history,
                    usage_limits=UsageLimits(request_limit=8, tool_calls_limit=6),
                    timeout=45,
                )
                analysis_history = follow_up.all_messages()
                if isinstance(follow_up.output, Clarification):
                    print(follow_up.output.question)
                    continue
                if not isinstance(follow_up.output, ReviseBaseline):
                    show_report(ReportEvidence(deps.baseline, tuple(deps.comparisons), deps.show_baseline))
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
            break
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
            _show_proposal(pending)
            if revising:
                print("Type 'cancel' to return to the confirmed search.")

    if last_report is not None:
        print(f"\nFinal report\n{last_report}", flush=True)
    elif analysis is not None:
        print("No confirmed search to report.")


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
        run_proposal_session(create_proposal_agent(model), options, analysis, reporter=create_reporting_agent(model))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
