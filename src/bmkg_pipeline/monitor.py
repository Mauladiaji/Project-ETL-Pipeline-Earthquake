"""Step 6 - Observe: data quality checks after the load, and the run history in pipeline_runs.

A failed check is a warning, not a failed run: the pipeline worked, the data needs a look
(DECISIONS.md no. 46).
"""
import psycopg

# The business key includes the position, so a revised position shows up as a second row with the
# same event time (DECISIONS.md no. 22). Two real earthquakes in the same second would also match.
SHARED_EVENT_TIMES = """
SELECT event_time_utc, count(*)
FROM earthquakes
GROUP BY event_time_utc
HAVING count(*) > 1
ORDER BY event_time_utc
"""

INSERT_RUN = """
INSERT INTO pipeline_runs (
    started_at, status, failed_feeds, valid_records, rejected_records,
    inserted, updated, unchanged, quality_warnings
) VALUES (
    %(started_at)s, %(status)s, %(failed_feeds)s, %(valid_records)s, %(rejected_records)s,
    %(inserted)s, %(updated)s, %(unchanged)s, %(quality_warnings)s
)
"""


def check_quality(conn: psycopg.Connection, rejected_count: int) -> list[str]:
    """Return one warning per problem found (empty list = all checks passed)."""
    warnings = []
    shared = conn.execute(SHARED_EVENT_TIMES).fetchall()
    if shared:
        times = ", ".join(event_time.isoformat() for event_time, _ in shared[:5])
        warnings.append(f"{len(shared)} event times have more than one row (revised position?): {times}")
    if rejected_count:
        warnings.append(f"{rejected_count} records were quarantined in this run")
    return warnings


def record_run(conn: psycopg.Connection, run: dict) -> None:
    """Insert one row into pipeline_runs; the dict keys match the placeholders in INSERT_RUN."""
    with conn.transaction():
        conn.execute(INSERT_RUN, run)
