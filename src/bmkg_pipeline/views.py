"""Create or replace the BigQuery reporting views from sql/bigquery/views/*.sql (DECISIONS.md no. 69).

The SQL files write `{dataset}` where the project and dataset go, so the same files work in any project.
The views are read by the Looker Studio dashboard; they hold no data of their own.

    python -m src.bmkg_pipeline.views --project <project> --dataset <dataset> [--dry-run]

--project and --dataset default to GCP_PROJECT and BQ_DATASET.
"""
import argparse
import logging
import os
import sys
from pathlib import Path

from .config import REPO_ROOT
from .logging_setup import setup_logging

VIEWS_DIR = REPO_ROOT / "sql" / "bigquery" / "views"
PLACEHOLDER = "{dataset}"

logger = logging.getLogger(__name__)


def view_files(directory: Path = VIEWS_DIR) -> list[Path]:
    """One file per view, named after the view; applied in name order."""
    return sorted(directory.glob("*.sql"))


def render(sql: str, project: str, dataset: str) -> str:
    # Plain replace, not str.format: the SQL itself may contain braces.
    return sql.replace(PLACEHOLDER, f"{project}.{dataset}")


def create_views(client, project: str, dataset: str, files: list[Path]) -> list[str]:
    """Run every file's CREATE OR REPLACE VIEW. Safe to run again: it only replaces definitions."""
    for path in files:
        client.query(render(path.read_text(encoding="utf-8"), project, dataset)).result()
        logger.info("View created or replaced: %s.%s", dataset, path.stem)
    return [path.stem for path in files]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create or replace the BigQuery reporting views.")
    parser.add_argument("--project", default=os.environ.get("GCP_PROJECT"))
    parser.add_argument("--dataset", default=os.environ.get("BQ_DATASET"))
    parser.add_argument("--dry-run", action="store_true", help="print the SQL instead of running it")
    args = parser.parse_args(argv)
    if not args.project or not args.dataset:
        parser.error("--project and --dataset are required (or set GCP_PROJECT and BQ_DATASET)")

    setup_logging("INFO")
    files = view_files()
    if not files:
        logger.error("No view files found in %s", VIEWS_DIR)
        return 1

    if args.dry_run:
        for path in files:
            print(f"-- {path.name}\n{render(path.read_text(encoding='utf-8'), args.project, args.dataset)}")
        return 0

    # Imported here so the dry run and the unit tests need no Google libraries or credentials.
    from google.api_core import exceptions
    from google.cloud import bigquery

    try:
        with bigquery.Client(project=args.project) as client:
            create_views(client, args.project, args.dataset, files)
    except exceptions.GoogleAPICallError as exc:
        logger.error("Creating the views failed: %s", exc)
        return 1
    logger.info("%d views are up to date", len(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
