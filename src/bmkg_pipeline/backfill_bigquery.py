"""Backfill for BigQuery: one set-based rebuild instead of one MERGE per run.

Replaying hundreds of runs one by one would mean hundreds of slow, billed queries. Here all rows go
into one staging table and a single query derives the final state (DECISIONS.md no. 63). The result
is checked against the same independent expectation as the PostgreSQL backfill.

BigQuery cannot lock the tables, so pause the scheduler before running this with --commit.
"""
import logging
from concurrent.futures import ThreadPoolExecutor

from .backfill import _expected_state, _key, _read_payloads, read_runs, state_problems
from .config import Config
from .process import process_run
from .warehouse import open_warehouse

logger = logging.getLogger(__name__)

# Below the HTTP connection pool of the storage client (10), so threads never wait for a connection.
READ_WORKERS = 8


def run(cfg: Config, commit: bool) -> list[str]:
    """Rebuild the BigQuery tables from the raw zone; return the failed checks (empty = success)."""
    runs = read_runs(cfg.raw_data_dir)
    if not runs:
        raise ValueError(f"No raw runs found under {cfg.raw_data_dir}")

    # One network request per raw file: reading them one by one took 10 minutes for 1,700 files.
    # map() keeps the order of `runs`, which the replay depends on.
    with ThreadPoolExecutor(max_workers=READ_WORKERS) as pool:
        payloads = list(pool.map(_read_payloads, [files for _, files in runs]))

    rows, rejected, history = [], [], []
    for (stamp, _), run_payloads in zip(runs, payloads):
        run_rows, run_rejected, _ = process_run(run_payloads, stamp)
        rows += run_rows
        rejected += run_rejected
        history.append((stamp, run_rows))
    expected = _expected_state(history)
    logger.info(
        "Read %d runs (%s .. %s): %d rows, %d rejected, %d earthquakes expected",
        len(runs), runs[0][0].isoformat(), runs[-1][0].isoformat(), len(rows), len(rejected), len(expected),
    )

    def check(new_table: list, existing: list) -> list[str]:
        table = {
            _key(r["event_time_utc"], r["latitude"], r["longitude"]): (
                float(r["magnitude"]), float(r["depth_km"]), r["tsunami_potential"], r["ingested_at"]
            )
            for r in new_table
        }
        keys_before = {_key(r["event_time_utc"], r["latitude"], r["longitude"]) for r in existing}
        logger.info("Earthquakes: %d before, %d after rebuild", len(keys_before), len(table))
        problems = state_problems(table, keys_before, expected)
        if len(new_table) != len(table):
            problems.append(f"{len(new_table) - len(table)} duplicate business keys in the new table")
        for problem in problems:
            logger.error("Check failed: %s", problem)
        return problems

    with open_warehouse(cfg) as warehouse:
        problems = warehouse.rebuild(rows, rejected, check, commit)

    if problems or not commit:
        logger.info("Nothing published (%s)", "checks failed" if problems else "dry run")
    else:
        logger.info("Committed: the tables now hold the rebuilt data")
    return problems
