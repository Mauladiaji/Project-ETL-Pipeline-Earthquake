"""Step 5 - Load: merges (upserts) records into the target table by unique key. This is where idempotency happens.

Pattern: copy the run's rows into a temporary staging table, then apply ONE MERGE from staging into
earthquakes. The same pattern works in BigQuery (load to staging, then MERGE), which keeps the code
portable (DECISIONS.md no. 1). The business key is (event_time_utc, latitude, longitude),
DECISIONS.md no. 22, enforced by sql/003_add_business_key.sql.
"""
import logging

import psycopg
from psycopg.types.json import Jsonb

from .config import Config

logger = logging.getLogger(__name__)

# Columns produced by transform_record, in table order. The dict keys match the column names,
# so rows can be inserted with named parameters (%(event_time_utc)s, ...).
COLUMNS = (
    "event_time_utc", "latitude", "longitude", "magnitude", "depth_km",
    "region", "tsunami_potential", "source_feed", "ingested_at",
)

# Same column types as earthquakes, without id. ON COMMIT DROP: the table disappears when the
# transaction ends, so nothing is left behind.
CREATE_STAGING = """
DROP TABLE IF EXISTS stg_earthquakes;
CREATE TEMP TABLE stg_earthquakes (
    event_time_utc    TIMESTAMPTZ,
    latitude          NUMERIC(8,5),
    longitude         NUMERIC(8,5),
    magnitude         NUMERIC(4,2),
    depth_km          NUMERIC(6,2),
    region            TEXT,
    tsunami_potential TEXT,
    source_feed       TEXT,
    ingested_at       TIMESTAMPTZ
) ON COMMIT DROP
"""

INSERT_STAGING = (
    f"INSERT INTO stg_earthquakes ({', '.join(COLUMNS)}) "
    f"VALUES ({', '.join(f'%({c})s' for c in COLUMNS)})"
)

# Number of distinct earthquakes in this run (one feed can repeat another's earthquake).
COUNT_STAGED_KEYS = """
SELECT count(*) FROM (SELECT DISTINCT event_time_utc, latitude, longitude FROM stg_earthquakes) AS k
"""

# Insert new earthquakes, update revised ones, skip unchanged ones (decisions no. 22 and 37-39).
# RETURNING merge_action() reports 'INSERT' or 'UPDATE' for every row the MERGE touched (Postgres 17);
# unchanged rows are not returned.
MERGE_SQL = """
MERGE INTO earthquakes AS t
USING (
    -- One row per earthquake: several feeds can report the same one in a single run.
    -- Keep the most authoritative feed so the choice is the same on every run.
    -- Exception: "gempadirasakan" never sends a tsunami potential, so that column takes the first
    -- non-empty value across the feeds (in the same priority order).
    SELECT DISTINCT ON (event_time_utc, latitude, longitude)
           event_time_utc, latitude, longitude, magnitude, depth_km, region,
           first_value(tsunami_potential) OVER (
               PARTITION BY event_time_utc, latitude, longitude
               ORDER BY (tsunami_potential IS NULL), feed_priority
           ) AS tsunami_potential,
           source_feed, ingested_at
    FROM (
        SELECT *,
               CASE source_feed
                   WHEN 'gempaterkini'   THEN 1
                   WHEN 'gempadirasakan' THEN 2
                   ELSE 3                       -- autogempa
               END AS feed_priority
        FROM stg_earthquakes
    ) AS staged
    ORDER BY event_time_utc, latitude, longitude, feed_priority
) AS s
ON  t.event_time_utc = s.event_time_utc
AND t.latitude       = s.latitude
AND t.longitude      = s.longitude
-- Update only when a value changed. IS DISTINCT FROM also catches a change from NULL to a value.
-- An empty tsunami potential never overwrites a stored one (COALESCE): it only means that the feed
-- carrying the value has moved on. ingested_at, source_feed and region are left out: they would
-- make every row look "changed".
WHEN MATCHED AND (t.magnitude, t.depth_km, t.tsunami_potential)
       IS DISTINCT FROM (s.magnitude, s.depth_km, COALESCE(s.tsunami_potential, t.tsunami_potential))
    THEN UPDATE SET
        magnitude         = s.magnitude,
        depth_km          = s.depth_km,
        tsunami_potential = COALESCE(s.tsunami_potential, t.tsunami_potential)
WHEN NOT MATCHED
    THEN INSERT (
        event_time_utc, latitude, longitude, magnitude, depth_km,
        region, tsunami_potential, source_feed, ingested_at
    ) VALUES (
        s.event_time_utc, s.latitude, s.longitude, s.magnitude, s.depth_km,
        s.region, s.tsunami_potential, s.source_feed, s.ingested_at
    )
RETURNING merge_action()
"""


def connect(cfg: Config) -> psycopg.Connection:
    """Open a connection to the target Postgres database described by the config."""
    return psycopg.connect(
        host=cfg.postgres_host,
        port=cfg.postgres_port,
        dbname=cfg.postgres_db,
        user=cfg.postgres_user,
        password=cfg.postgres_password,
        connect_timeout=10,  # seconds; without it a run can hang for minutes when the database is down
    )


def load_earthquakes(conn: psycopg.Connection, rows: list[dict]) -> dict[str, int]:
    """Merge transformed rows into earthquakes; return how many were inserted, updated, unchanged.

    Runs in one transaction: either every row of the run is applied or none is.
    """
    counts = {"inserted": 0, "updated": 0, "unchanged": 0}
    if not rows:
        return counts

    with conn.transaction():
        conn.execute(CREATE_STAGING)
        with conn.cursor() as cur:
            cur.executemany(INSERT_STAGING, rows)
        staged_keys = conn.execute(COUNT_STAGED_KEYS).fetchone()[0]

        for (action,) in conn.execute(MERGE_SQL).fetchall():
            if action == "INSERT":
                counts["inserted"] += 1
            elif action == "UPDATE":
                counts["updated"] += 1

    # Matched rows whose values did not change are neither inserted nor updated.
    counts["unchanged"] = staged_keys - counts["inserted"] - counts["updated"]
    return counts


def load_quarantine(conn: psycopg.Connection, rejected: list[dict]) -> int:
    """Insert rejected records into quarantine and return how many were written.

    Each item: {"source_feed": str, "ingested_at": datetime, "record": dict, "reasons": list[str]}.
    """
    if not rejected:
        return 0

    # Append-only: every rejection is its own event, so a record still rejected in a later run is
    # written again (plain INSERT, not MERGE). id and rejected_at are filled in by the database.
    sql = (
        "INSERT INTO quarantine (source_feed, ingested_at, record, reasons) "
        "VALUES (%(source_feed)s, %(ingested_at)s, %(record)s, %(reasons)s)"
    )
    # psycopg needs Jsonb(...) to send a dict to a JSONB column; a list of str becomes TEXT[] on its own.
    params = [
        {**item, "record": Jsonb(item["record"])}
        for item in rejected
    ]

    with conn.transaction():
        with conn.cursor() as cur:
            cur.executemany(sql, params)

    return len(rejected)
