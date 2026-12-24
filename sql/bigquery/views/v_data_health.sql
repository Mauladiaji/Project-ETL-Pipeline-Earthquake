-- One row of health checks for the dashboard's scorecards: is the data unique, fresh and complete?
-- `{dataset}` is replaced with project.dataset by `python -m src.bmkg_pipeline.views`.
CREATE OR REPLACE VIEW `{dataset}.v_data_health`
OPTIONS (description = "One row of data and pipeline health checks for the dashboard scorecards.")
AS
WITH quakes AS (
  SELECT
    COUNT(*) AS earthquakes,
    -- Both should be 0: one row per business key (DECISIONS.md no. 22) and per quake_id.
    COUNT(*) - COUNT(DISTINCT TO_JSON_STRING(STRUCT(event_time_utc, latitude, longitude))) AS duplicate_business_keys,
    COUNT(*) - COUNT(DISTINCT quake_id) AS duplicate_quake_ids,
    MAX(event_time_utc) AS latest_earthquake_utc
  FROM `{dataset}.earthquakes`
),

latency AS (
  -- Median delay from earthquake to first sighting, over the last 30 days. Only earthquakes that
  -- happened after the pipeline's first run count (see seen_live in v_earthquakes).
  SELECT
    APPROX_QUANTILES(TIMESTAMP_DIFF(ingested_at, event_time_utc, MINUTE), 2)[SAFE_OFFSET(1)]
      AS median_minutes_to_ingest_30d
  FROM `{dataset}.earthquakes`
  WHERE event_time_utc >= (SELECT MIN(ingested_at) FROM `{dataset}.earthquakes`)
    AND event_time_utc >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 DAY)
),

runs AS (
  SELECT
    MAX(IF(status = "ok", finished_at, NULL)) AS last_successful_run_at,
    COUNTIF(status = "ok" AND started_at >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 24 HOUR))
      AS successful_runs_24h,
    COUNTIF(status = "failed" AND started_at >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 24 HOUR))
      AS failed_runs_24h
  FROM `{dataset}.pipeline_runs`
),

rejected AS (
  SELECT
    COUNT(*) AS quarantined_total,
    COUNTIF(ingested_at >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)) AS quarantined_7d
  FROM `{dataset}.quarantine`
)

SELECT
  quakes.earthquakes,
  quakes.duplicate_business_keys,
  quakes.duplicate_quake_ids,
  quakes.latest_earthquake_utc,
  latency.median_minutes_to_ingest_30d,
  runs.last_successful_run_at,
  ROUND(TIMESTAMP_DIFF(CURRENT_TIMESTAMP(), runs.last_successful_run_at, MINUTE) / 60, 1)
    AS hours_since_last_successful_run,
  runs.successful_runs_24h,
  runs.failed_runs_24h,
  rejected.quarantined_total,
  rejected.quarantined_7d,
  CURRENT_TIMESTAMP() AS checked_at
FROM quakes, latency, runs, rejected
