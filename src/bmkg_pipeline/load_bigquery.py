"""BigQuery version of load.py and monitor.py. The rules are the same as for PostgreSQL:

- one row per earthquake per run by feed priority, the tsunami potential from the first feed that
  has one (DECISIONS.md no. 38 and 40);
- update only when magnitude, depth or potential changed; an empty potential never overwrites (no. 39);
- the business key is (event_time_utc, latitude, longitude) (no. 22).

Differences: data arrives through free load jobs into a staging table, quake_id is a hash of the
business key (no. 60), and BigQuery enforces no unique constraint, so duplicates are checked after
every load.
"""
import re
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from google.api_core import exceptions
from google.auth.exceptions import GoogleAuthError
from google.cloud import bigquery

from .config import Config
from .warehouse import LoadError

COLUMNS = (
    "event_time_utc", "latitude", "longitude", "magnitude", "depth_km",
    "region", "tsunami_potential", "source_feed", "ingested_at",
)
EARTHQUAKE_COLUMNS = ", ".join(("quake_id",) + COLUMNS)
STAGING_SCHEMA = [
    bigquery.SchemaField("event_time_utc", "TIMESTAMP"),
    bigquery.SchemaField("latitude", "NUMERIC"),
    bigquery.SchemaField("longitude", "NUMERIC"),
    bigquery.SchemaField("magnitude", "NUMERIC"),
    bigquery.SchemaField("depth_km", "NUMERIC"),
    bigquery.SchemaField("region", "STRING"),
    bigquery.SchemaField("tsunami_potential", "STRING"),
    bigquery.SchemaField("source_feed", "STRING"),
    bigquery.SchemaField("ingested_at", "TIMESTAMP"),
]
QUARANTINE_SCHEMA = [
    bigquery.SchemaField("source_feed", "STRING"),
    bigquery.SchemaField("ingested_at", "TIMESTAMP"),
    bigquery.SchemaField("record", "JSON"),
    bigquery.SchemaField("reasons", "STRING", mode="REPEATED"),
    bigquery.SchemaField("rejected_at", "TIMESTAMP"),
]

FEED_PRIORITY = "CASE source_feed WHEN 'gempaterkini' THEN 1 WHEN 'gempadirasakan' THEN 2 ELSE 3 END"
QUAKE_ID = (
    "TO_HEX(SHA256(CONCAT(FORMAT_TIMESTAMP('%Y-%m-%dT%H:%M:%SZ', event_time_utc, 'UTC'), '|', "
    "CAST(latitude AS STRING), '|', CAST(longitude AS STRING))))"
)

MERGE_SQL = """
MERGE `{dataset}.earthquakes` AS t
USING (
    SELECT
        {quake_id} AS quake_id,
        event_time_utc, latitude, longitude, magnitude, depth_km, region,
        FIRST_VALUE(tsunami_potential IGNORE NULLS) OVER (
            PARTITION BY event_time_utc, latitude, longitude ORDER BY feed_priority
            ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
        ) AS tsunami_potential,
        source_feed, ingested_at
    FROM (SELECT *, {priority} AS feed_priority FROM `{staging}`)
    WHERE TRUE
    QUALIFY ROW_NUMBER() OVER (PARTITION BY event_time_utc, latitude, longitude ORDER BY feed_priority) = 1
) AS s
ON  t.event_time_utc = s.event_time_utc
AND t.latitude       = s.latitude
AND t.longitude      = s.longitude
WHEN MATCHED AND (
       t.magnitude IS DISTINCT FROM s.magnitude
    OR t.depth_km IS DISTINCT FROM s.depth_km
    OR t.tsunami_potential IS DISTINCT FROM COALESCE(s.tsunami_potential, t.tsunami_potential)
) THEN UPDATE SET
    magnitude         = s.magnitude,
    depth_km          = s.depth_km,
    tsunami_potential = COALESCE(s.tsunami_potential, t.tsunami_potential)
WHEN NOT MATCHED THEN INSERT ({columns}) VALUES ({source_columns})
"""

# The state the table should have after replaying every run (used by the backfill): latest measured
# values, latest non-empty potential, and region, feed and ingest time of the first sighting.
FINAL_STATE_SQL = """
CREATE OR REPLACE TABLE `{target}` OPTIONS (expiration_timestamp = TIMESTAMP_ADD(CURRENT_TIMESTAMP(), INTERVAL 1 HOUR)) AS
WITH per_run AS (  -- one row per earthquake per run, exactly as the MERGE would see it
    SELECT
        event_time_utc, latitude, longitude, magnitude, depth_km, region, source_feed, ingested_at,
        FIRST_VALUE(tsunami_potential IGNORE NULLS) OVER (
            PARTITION BY event_time_utc, latitude, longitude, ingested_at ORDER BY feed_priority
            ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
        ) AS tsunami_potential
    FROM (SELECT *, {priority} AS feed_priority FROM `{staging}`)
    WHERE TRUE
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY event_time_utc, latitude, longitude, ingested_at ORDER BY feed_priority
    ) = 1
),
per_quake AS (
    SELECT
        event_time_utc, latitude, longitude,
        ARRAY_AGG(STRUCT(magnitude, depth_km) ORDER BY ingested_at DESC LIMIT 1)[OFFSET(0)] AS latest,
        ARRAY_AGG(STRUCT(region, source_feed) ORDER BY ingested_at LIMIT 1)[OFFSET(0)] AS first,
        ARRAY_AGG(tsunami_potential IGNORE NULLS ORDER BY ingested_at DESC LIMIT 1)[SAFE_OFFSET(0)] AS tsunami_potential,
        MIN(ingested_at) AS ingested_at
    FROM per_run
    GROUP BY event_time_utc, latitude, longitude
)
SELECT
    {quake_id} AS quake_id,
    event_time_utc, latitude, longitude, latest.magnitude AS magnitude, latest.depth_km AS depth_km,
    first.region AS region, tsunami_potential, first.source_feed AS source_feed, ingested_at
FROM per_quake
"""


def _to_json_row(row: dict) -> dict:
    """A transform_record row as a load-job row. Numbers go as text so no precision is lost."""
    return {
        **row,
        "event_time_utc": row["event_time_utc"].isoformat(),
        "ingested_at": row["ingested_at"].isoformat(),
        "latitude": f"{row['latitude']:.5f}",
        "longitude": f"{row['longitude']:.5f}",
        "magnitude": f"{row['magnitude']:.2f}",
        "depth_km": f"{row['depth_km']:.2f}",
    }


def _quarantine_row(item: dict, now: datetime) -> dict:
    return {
        "source_feed": item["source_feed"],
        "ingested_at": item["ingested_at"].isoformat(),
        "record": item["record"],
        "reasons": item["reasons"],
        "rejected_at": now.isoformat(),
    }


class BigQueryWarehouse:
    def __init__(self, client: bigquery.Client, project: str, dataset: str):
        # The names end up inside SQL text, so only plain identifiers are accepted.
        if not re.fullmatch(r"[a-z0-9-]+", project) or not re.fullmatch(r"\w+", dataset):
            raise ValueError(f"Invalid BigQuery project or dataset name: {project!r}, {dataset!r}")
        self.client = client
        self.dataset = f"{project}.{dataset}"

    def _query(self, sql: str):
        job = self.client.query(sql)
        job.result()  # wait, and raise on error
        return job

    def _append(self, table_id: str, rows: list[dict], schema: list | None = None) -> None:
        # For the permanent tables, use their own schema (defined once, in infra/): a load job
        # that disagrees, even only about REQUIRED, is rejected.
        schema = schema or self.client.get_table(table_id).schema
        config = bigquery.LoadJobConfig(schema=schema, write_disposition="WRITE_APPEND")
        self.client.load_table_from_json(rows, table_id, job_config=config).result()

    @contextmanager
    def _staging(self, name: str, rows: list[dict], schema: list):
        """A temporary table holding the rows; it expires on its own if the process dies."""
        table_id = f"{self.dataset}.{name}_{uuid.uuid4().hex}"
        table = bigquery.Table(table_id, schema=schema)
        table.expires = datetime.now(timezone.utc) + timedelta(hours=1)
        self.client.create_table(table)
        try:
            if rows:
                self._append(table_id, rows, schema)
            yield table_id
        finally:
            self.client.delete_table(table_id, not_found_ok=True)

    def load_earthquakes(self, rows: list[dict]) -> dict[str, int]:
        if not rows:
            return {"inserted": 0, "updated": 0, "unchanged": 0}
        keys = {(r["event_time_utc"], round(r["latitude"], 5), round(r["longitude"], 5)) for r in rows}
        with self._staging("stg_earthquakes", [_to_json_row(r) for r in rows], STAGING_SCHEMA) as staging:
            job = self._query(MERGE_SQL.format(
                dataset=self.dataset, staging=staging, quake_id=QUAKE_ID, priority=FEED_PRIORITY,
                columns=EARTHQUAKE_COLUMNS,
                source_columns=", ".join(f"s.{c}" for c in ("quake_id",) + COLUMNS),
            ))
        stats = job.dml_stats
        inserted, updated = stats.inserted_row_count, stats.updated_row_count
        return {"inserted": inserted, "updated": updated, "unchanged": len(keys) - inserted - updated}

    def load_quarantine(self, rejected: list[dict]) -> int:
        if not rejected:
            return 0
        now = datetime.now(timezone.utc)
        self._append(f"{self.dataset}.quarantine", [_quarantine_row(i, now) for i in rejected])
        return len(rejected)

    def check_quality(self, rejected_count: int) -> list[str]:
        warnings = []
        shared = list(self.client.query(
            f"SELECT event_time_utc FROM `{self.dataset}.earthquakes` "
            "GROUP BY event_time_utc HAVING COUNT(*) > 1 ORDER BY event_time_utc"
        ).result())
        if shared:
            times = ", ".join(row["event_time_utc"].isoformat() for row in shared[:5])
            warnings.append(f"{len(shared)} event times have more than one row (revised position?): {times}")
        # PostgreSQL rejects a duplicate key by itself; BigQuery does not, so look for it.
        duplicates = list(self.client.query(
            f"SELECT quake_id FROM `{self.dataset}.earthquakes` GROUP BY quake_id HAVING COUNT(*) > 1"
        ).result())
        if duplicates:
            warnings.append(f"{len(duplicates)} earthquakes are stored more than once (duplicate business key)")
        if rejected_count:
            warnings.append(f"{rejected_count} records were quarantined in this run")
        return warnings

    def record_run(self, run: dict) -> None:
        row = {**run, "started_at": run["started_at"].isoformat(),
               "finished_at": datetime.now(timezone.utc).isoformat()}
        self._append(f"{self.dataset}.pipeline_runs", [row])

    def rebuild(self, rows: list[dict], rejected: list[dict], check, commit: bool) -> list[str]:
        """Rebuild earthquakes and quarantine from the rows of every run (set-based backfill).

        The new state is built in a temporary table, checked there, and only then published in one
        transaction ("write, audit, publish"). check(new_table, existing_keys) returns problems.
        """
        now = datetime.now(timezone.utc)
        with self._staging("stg_backfill", [_to_json_row(r) for r in rows], STAGING_SCHEMA) as staging, \
             self._staging("stg_quarantine", [_quarantine_row(i, now) for i in rejected], QUARANTINE_SCHEMA) as rejects:
            final = f"{staging}_final"
            try:
                self._query(FINAL_STATE_SQL.format(
                    target=final, staging=staging, quake_id=QUAKE_ID, priority=FEED_PRIORITY
                ))
                new_table = list(self.client.query(f"SELECT {EARTHQUAKE_COLUMNS} FROM `{final}`").result())
                existing = list(self.client.query(
                    f"SELECT event_time_utc, latitude, longitude FROM `{self.dataset}.earthquakes`"
                ).result())
                problems = check(new_table, existing)
                if commit and not problems:
                    self._query(
                        "BEGIN TRANSACTION;\n"
                        f"DELETE FROM `{self.dataset}.earthquakes` WHERE TRUE;\n"
                        f"INSERT INTO `{self.dataset}.earthquakes` ({EARTHQUAKE_COLUMNS}) "
                        f"SELECT {EARTHQUAKE_COLUMNS} FROM `{final}`;\n"
                        f"DELETE FROM `{self.dataset}.quarantine` WHERE TRUE;\n"
                        f"INSERT INTO `{self.dataset}.quarantine` (source_feed, ingested_at, record, reasons, rejected_at) "
                        f"SELECT source_feed, ingested_at, record, reasons, rejected_at FROM `{rejects}`;\n"
                        "COMMIT TRANSACTION;"
                    )
                return problems
            finally:
                self.client.delete_table(final, not_found_ok=True)


@contextmanager
def open_bigquery(cfg: Config):
    """Yield a BigQueryWarehouse; Google errors become LoadError."""
    try:
        client = bigquery.Client(project=cfg.gcp_project)
        try:
            yield BigQueryWarehouse(client, cfg.gcp_project, cfg.bq_dataset)
        finally:
            client.close()
    except (exceptions.GoogleAPIError, GoogleAuthError, OSError) as exc:
        raise LoadError(str(exc)) from exc
