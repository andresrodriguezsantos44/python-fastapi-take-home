"""Load the coffee health CSV into Postgres.

Usage:
    uv run python scripts/load_data.py data/coffee_health_raw.csv
"""

import argparse
import io
import sys
from pathlib import Path

import psycopg

# Running this file directly puts scripts/ on the import path instead of the project root.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings
from app.ingest.loader import LoadError, Summary, load


def main() -> None:
    parser = argparse.ArgumentParser(description="Load the coffee health CSV into Postgres.")
    parser.add_argument("csv_path", type=Path)
    args = parser.parse_args()
    # A character the terminal cannot show must not turn a finished load into a failure.
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        with psycopg.connect(settings.database_url, connect_timeout=10) as conn:
            summary = load(conn, args.csv_path)
    except (LoadError, psycopg.Error) as error:
        sys.exit(f"Error: {error}")
    print_summary(summary)


def print_summary(summary: Summary) -> None:
    unchanged = summary.loaded - summary.inserted - summary.updated
    details = (
        f"({summary.inserted:,} new, {summary.updated:,} updated, {unchanged:,} unchanged; "
        f"{summary.outcomes.get('corrected', 0):,} after a format fix)"
    )
    not_loaded = summary.lines - summary.loaded
    print(f"{'Lines read':<14}{summary.lines:>12,}")
    print(f"{'  Loaded':<14}{summary.loaded:>12,}  {details}")
    for outcome in ("invalid", "superseded", "duplicate", "blank"):
        print(f"{'  ' + outcome.capitalize():<14}{summary.outcomes.get(outcome, 0):>12,}")
    print(f"\nRows in coffee_records: {summary.table_rows:,}")

    if summary.issues:
        print("\nLines not loaded (original content in ingest_audit):")
        for line, outcome, reason in summary.issues:
            print(f"  Line {line:<8} {outcome:<11} {reason}")
        if not_loaded > len(summary.issues):
            print(f"  ... and {not_loaded - len(summary.issues):,} more in ingest_audit")


if __name__ == "__main__":
    main()
