"""Entry point: runs the six pipeline steps in order for a single run."""
import logging
import sys
from datetime import datetime, timezone

import psycopg

from .config import REPO_ROOT, load_config
from .extract import VALID_FEEDS, ExtractError, fetch_feed
from .land import land_raw
from .load import connect, load_earthquakes, load_quarantine
from .logging_setup import setup_logging
from .monitor import check_quality, record_run
from .process import process_run

logger = logging.getLogger(__name__)


def main() -> int:
    """Run one pipeline cycle and return a process exit code.

    0 = every feed was fetched and landed and the run was loaded into the database; 1 otherwise.
    """
    # Load the configuration once, outside any try: a broken .env should stop the run
    # immediately instead of failing the same way for every feed.
    cfg = load_config()

    setup_logging(cfg.log_level, str(REPO_ROOT / "logs"))
    logger.info("Pipeline run started")

    # One timestamp for the whole run: it names the raw files and is stored on every row,
    # so a row can always be traced back to the exact raw file it came from.
    ingested_at = datetime.now(timezone.utc)

    # Phase 1 - fetch and land every feed. The three feeds are independent: one failing must
    # not stop the others, because BMKG keeps no history and data that is not fetched now
    # can be lost.
    failed_feeds = []
    landed = {}  # feed name -> payload, for the processing phase
    for feed_name in VALID_FEEDS:
        try:
            payload = fetch_feed(feed_name, cfg.bmkg_base_url)
            path = land_raw(feed_name, payload, cfg.raw_data_dir, ingested_at)
        except (ExtractError, OSError):
            # Only expected failures are caught (BMKG unreachable, disk problem).
            # Anything else is a bug and should surface.
            logger.exception("Feed '%s' failed", feed_name)
            failed_feeds.append(feed_name)
        else:
            landed[feed_name] = payload
            logger.info("Feed '%s' landed at %s", feed_name, path)

    # Phase 2 - validate and transform. It runs after ALL feeds are landed, so a bug or a
    # structure change here can never cost us raw data; the raw files allow a replay.
    rows, rejected, stats = process_run(landed, ingested_at)
    for item in rejected:
        logger.warning(
            "Rejected record from '%s' (DateTime=%s): %s",
            item["source_feed"], item["record"].get("DateTime"), "; ".join(item["reasons"]),
        )
    for feed_name, total, valid, rejected_count in stats:
        logger.info("Feed '%s': %d records, %d valid, %d rejected", feed_name, total, valid, rejected_count)

    # Phase 3 - load. All feeds go in together: the MERGE picks one row per earthquake across
    # feeds (feed priority, DECISIONS.md no. 38).
    load_failed = False
    counts = {"inserted": None, "updated": None, "unchanged": None}
    try:
        with connect(cfg) as conn:
            counts = load_earthquakes(conn, rows)
            quarantined = load_quarantine(conn, rejected)
    except psycopg.Error:
        # Database down or rejecting the data. Nothing is lost: the raw files are already
        # saved and can be replayed. The run is still reported as failed.
        logger.exception("Load failed; raw files are kept for replay")
        load_failed = True
    else:
        logger.info(
            "Load finished: %d inserted, %d updated, %d unchanged, %d quarantined",
            counts["inserted"], counts["updated"], counts["unchanged"], quarantined,
        )

    # Phase 4 - observe: check the data, then record the run. A separate connection, so a failed
    # load can still be recorded when the database itself is reachable.
    record_failed = False
    try:
        with connect(cfg) as conn:
            warnings = [] if load_failed else check_quality(conn, len(rejected))
            for warning in warnings:
                logger.warning("Data quality: %s", warning)
            record_run(conn, {
                "started_at": ingested_at,
                "status": "failed" if failed_feeds or load_failed else "ok",
                "failed_feeds": failed_feeds,
                "valid_records": len(rows),
                "rejected_records": len(rejected),
                "inserted": counts["inserted"],
                "updated": counts["updated"],
                "unchanged": counts["unchanged"],
                "quality_warnings": warnings,
            })
    except psycopg.Error:
        logger.exception("Could not check or record the run")
        record_failed = True

    # One summary line per run: this is the line to look for in the log.
    failed = bool(failed_feeds) or load_failed or record_failed
    succeeded = len(VALID_FEEDS) - len(failed_feeds)
    log = logger.error if failed else logger.info
    log(
        "Pipeline run finished: %d succeeded, %d failed %s; %d valid records, %d rejected; load %s",
        succeeded, len(failed_feeds), failed_feeds, len(rows), len(rejected),
        "FAILED" if load_failed else "ok",
    )

    # The exit code is the report to the scheduler: non-zero when a feed could not be
    # fetched or landed, or the database step failed. Rejected records and quality warnings
    # are signals about the data, not a failed run.
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
