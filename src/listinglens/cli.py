"""Command-line entry point for the historical catalogue."""

import argparse
import csv
import os
import sys
from pathlib import Path

import psycopg

from listinglens.catalogue import initialize_catalogue


def main() -> int:
    parser = argparse.ArgumentParser(description="Explore historical apartment listings.")
    parser.add_argument(
        "--init-catalogue",
        action="store_true",
        help="Initialize the catalogue and exit.",
    )
    args = parser.parse_args()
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

    if args.init_catalogue:
        return 0

    print("Welcome to ListingLens! Type 'exit' to quit.")
    while True:
        try:
            command = input("> ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if command in {"exit", "quit"}:
            break
        if command:
            print("Type 'exit' to quit.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
