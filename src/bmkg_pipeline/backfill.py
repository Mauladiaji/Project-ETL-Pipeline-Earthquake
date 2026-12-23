"""Rebuild `earthquakes` and `quarantine` from the raw zone (DECISIONS.md no. 42 and 43).

Every run is replayed in the order it happened, through the same validate, transform and load code
as a live run, inside ONE transaction. Nothing is kept unless every check passes.

    python -m src.bmkg_pipeline.backfill            # dry run: rebuild, check, roll back
    python -m src.bmkg_pipeline.backfill --commit   # rebuild, check, keep the result
"""
import argparse
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

from .config import REPO_ROOT, load_config
from .extract import VALID_FEEDS
from .gcs import is_gcs, list_objects
from .load import connect, load_earthquakes, load_quarantine
from .logging_setup import setup_logging
from .process import process_run
from .warehouse import LoadError

logger = logging.getLogger(__name__)

# Files of one run are at most this far apart. Early runs named each feed file with its own second.
RUN_GAP = timedelta(seconds=60)


def _raw_files(raw_dir: Path | str) -> list[tuple[str, object]]:
    """Return (path relative to the raw zone, readable file) from a folder or from gs://."""
    if is_gcs(raw_dir):
        return list_objects(str(raw_dir))
    root = Path(raw_dir)
    return [(path.relative_to(root).as_posix(), path) for path in root.glob("*/*/*.json")]


def read_runs(raw_dir: Path | str) -> list[tuple[datetime, dict]]:
    """Return the runs found in the raw zone, oldest first, as (run time, {feed: file})."""
    files = []
    for name, source in _raw_files(raw_dir):
        # <feed>/<YYYY-MM-DD>/<HHMMSS>Z.json, written by land.py
        parts = name.split("/")
        if len(parts) != 3 or parts[0] not in VALID_FEEDS or not parts[2].endswith(".json"):
            continue
        stamp = datetime.strptime(f"{parts[1]} {parts[2].removesuffix('.json')}", "%Y-%m-%d %H%M%SZ")
        files.append((stamp.replace(tzinfo=timezone.utc), parts[0], source))

    runs: list[tuple[datetime, dict]] = []
    for stamp, feed, source in sorted(files, key=lambda item: item[:2]):
        if not runs or feed in runs[-1][1] or stamp - runs[-1][0] > RUN_GAP:
            runs.append((stamp, {}))
        runs[-1][1][feed] = source
    return runs


def _read_payloads(files: dict[str, Path]) -> dict[str, dict]:
    payloads = {}
    for feed in VALID_FEEDS:  # same feed order as a live run
        if feed in files:
            try:
                payloads[feed] = json.loads(files[feed].read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise ValueError(f"Unreadable raw file: {files[feed]}") from exc
    return payloads


def _key(event_time, latitude, longitude) -> tuple:
    return (event_time, round(float(latitude), 5), round(float(longitude), 5))


def _expected_state(history: list[tuple[datetime, list[dict]]]) -> dict:
    """Derive from the replayed rows what each earthquake should look like, independently of the MERGE.

    History is sorted by run time here, so a replay in the wrong order would be caught.
    """
    expected: dict = {}
    for stamp, rows in sorted(history, key=lambda item: item[0]):
        in_run: dict = {}
        for row in rows:
            in_run.setdefault(_key(row["event_time_utc"], row["latitude"], row["longitude"]), []).append(row)
        for key, same_quake in in_run.items():
            state = expected.setdefault(key, {"first_seen": stamp, "potentials": set()})
            state["magnitudes"] = {round(r["magnitude"], 2) for r in same_quake}
            state["depths"] = {round(r["depth_km"], 2) for r in same_quake}
            potentials = {r["tsunami_potential"] for r in same_quake if r["tsunami_potential"] is not None}
            if potentials:  # an empty value never replaces a stored one (DECISIONS.md no. 40)
                state["potentials"] = potentials
    return expected


def state_problems(table: dict, keys_before: set, expected: dict) -> list[str]:
    """Compare a rebuilt table {key: (magnitude, depth, potential, ingested_at)} with what raw implies."""
    problems = []
    lost = keys_before - table.keys()
    if lost:
        problems.append(f"{len(lost)} earthquakes that were in the table are missing (incomplete raw zone?)")
    if table.keys() != expected.keys():
        problems.append(f"table has {len(table)} earthquakes, raw zone has {len(expected)}")

    wrong_value = wrong_first_seen = 0
    for key, state in expected.items():
        if key not in table:
            continue
        magnitude, depth, potential, ingested_at = table[key]
        allowed_potentials = state["potentials"] or {None}
        if magnitude not in state["magnitudes"] or depth not in state["depths"] or potential not in allowed_potentials:
            wrong_value += 1
        if ingested_at != state["first_seen"]:
            wrong_first_seen += 1
    if wrong_value:
        problems.append(f"{wrong_value} earthquakes differ from their latest raw snapshot")
    if wrong_first_seen:
        problems.append(f"{wrong_first_seen} earthquakes have an ingested_at that is not their first sighting")
    return problems


def _check(conn: psycopg.Connection, keys_before: set, expected: dict, rejected_total: int) -> list[str]:
    """Return the reasons the rebuilt tables must not be kept (empty list = all checks passed)."""
    table = {}
    for event_time, lat, lon, magnitude, depth, potential, ingested_at in conn.execute(
        "SELECT event_time_utc, latitude, longitude, magnitude, depth_km, tsunami_potential, ingested_at "
        "FROM earthquakes"
    ):
        table[_key(event_time, lat, lon)] = (float(magnitude), float(depth), potential, ingested_at)
    problems = state_problems(table, keys_before, expected)

    quarantined = conn.execute("SELECT count(*) FROM quarantine").fetchone()[0]
    if quarantined != rejected_total:
        problems.append(f"quarantine has {quarantined} rows, replay rejected {rejected_total}")
    return problems


def rebuild(conn: psycopg.Connection, raw_dir: Path, commit: bool) -> list[str]:
    """Rebuild both tables from raw in one transaction; return the failed checks (empty = success).

    The result is kept only when commit is True and no check failed.
    """
    problems: list[str] = []
    with conn.transaction():
        # Blocks other writers (a live run waits) while readers keep seeing the old data.
        conn.execute("LOCK TABLE earthquakes, quarantine IN EXCLUSIVE MODE")
        # Read the raw zone only after the lock, so a run that already loaded is included.
        runs = read_runs(raw_dir)
        if not runs:
            raise ValueError(f"No raw runs found under {raw_dir}")

        keys_before = {
            _key(*row) for row in conn.execute("SELECT event_time_utc, latitude, longitude FROM earthquakes")
        }
        # DELETE, not TRUNCATE: TRUNCATE would also block readers.
        conn.execute("DELETE FROM earthquakes")
        conn.execute("DELETE FROM quarantine")

        history = []
        totals = {"inserted": 0, "updated": 0, "unchanged": 0}
        rejected_total = 0
        for stamp, files in runs:
            rows, rejected, _ = process_run(_read_payloads(files), stamp)
            for name, value in load_earthquakes(conn, rows).items():
                totals[name] += value
            rejected_total += load_quarantine(conn, rejected)
            history.append((stamp, rows))

        expected = _expected_state(history)
        problems = _check(conn, keys_before, expected, rejected_total)

        logger.info(
            "Replayed %d runs (%s .. %s): %d inserted, %d updated, %d unchanged, %d quarantined",
            len(runs), runs[0][0].isoformat(), runs[-1][0].isoformat(),
            totals["inserted"], totals["updated"], totals["unchanged"], rejected_total,
        )
        logger.info("Earthquakes: %d before, %d after rebuild", len(keys_before), len(expected))

        # Not a failure: the signal promised in DECISIONS.md no. 22 for a revised time or position.
        shared_time = conn.execute(
            "SELECT count(*) FROM (SELECT event_time_utc FROM earthquakes "
            "GROUP BY event_time_utc HAVING count(*) > 1) AS t"
        ).fetchone()[0]
        if shared_time:
            logger.warning("%d event times have more than one row: check for a revised position", shared_time)

        for problem in problems:
            logger.error("Check failed: %s", problem)

        if problems or not commit:
            logger.info("Rolled back: the tables are unchanged (%s)", "checks failed" if problems else "dry run")
            raise psycopg.Rollback()
    if commit and not problems:
        logger.info("Committed: the tables now hold the rebuilt data")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rebuild the tables from the raw zone.")
    parser.add_argument("--commit", action="store_true", help="keep the result (default: dry run)")
    args = parser.parse_args(argv)

    cfg = load_config()
    setup_logging(cfg.log_level, str(REPO_ROOT / "logs"), cfg.log_format)
    logger.info("Backfill started (%s)", "commit" if args.commit else "dry run")
    try:
        if cfg.warehouse == "bigquery":
            from .backfill_bigquery import run  # one set-based rebuild instead of a replay

            problems = run(cfg, args.commit)
        else:
            with connect(cfg) as conn:
                problems = rebuild(conn, cfg.raw_data_dir, args.commit)
    except (psycopg.Error, LoadError, OSError, ValueError):
        logger.exception("Backfill failed: nothing was changed")
        return 1
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
