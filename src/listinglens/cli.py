"""Command-line entry point for the historical catalogue."""

import argparse
import csv
import os
import sys
from pathlib import Path

import psycopg
import pydantic_ai
from pydantic_ai.exceptions import AgentRunError, ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.messages import ModelMessage

from listinglens.catalogue import initialize_catalogue
from listinglens.models import ModelConfigurationError, configured_model
from listinglens.preferences import Criterion, Operator, SearchCriteria, SearchOptions, get_search_options
from listinglens.proposal_agent import Clarification, Proposal, create_proposal_agent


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


def run_proposal_session(agent: pydantic_ai.Agent[SearchOptions, Proposal], options: SearchOptions) -> None:
    print("Welcome to ListingLens. Describe the apartment you want to find in the historical catalogue.")
    print("Type 'exit' to quit.")
    history: list[ModelMessage] = []
    pending: SearchCriteria | None = None
    confirmed: SearchCriteria | None = None
    while True:
        try:
            message = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        command = message.casefold()
        if command in {"exit", "quit"}:
            return
        if command in {"confirm", "potwierdź", "potwierdz"}:
            if pending is None:
                print("There is no proposal ready to confirm.")
            else:
                confirmed, pending = pending, None
                print("Criteria confirmed for this session. Describe a change to revise them.")
            continue
        if not message:
            continue

        pending = None
        instructions = None
        if confirmed is not None:
            instructions = f"The buyer's confirmed criteria for this session\n{confirmed.model_dump_json()}"
        try:
            result = agent.run_sync(message, deps=options, message_history=history, instructions=instructions, timeout=45)
        except KeyboardInterrupt:
            print()
            return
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


def main() -> int:
    parser = argparse.ArgumentParser(description="Explore historical apartment listings.")
    parser.add_argument(
        "--init-catalogue",
        action="store_true",
        help="Initialize the catalogue and exit.",
    )
    args = parser.parse_args()
    try:
        agent = None if args.init_catalogue else create_proposal_agent(configured_model())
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
            options = get_search_options(connection) if agent is not None else None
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

    if agent is not None and options is not None:
        pydantic_ai.BANNER_ENABLED = False
        run_proposal_session(agent, options)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
