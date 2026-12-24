-- One row per UTC day since the hourly cloud schedule started: did every hour get a successful run,
-- and what did the runs write? The dashboard's "Pipeline health" page.
-- `{dataset}` is replaced with project.dataset by `python -m src.bmkg_pipeline.views`.
CREATE OR REPLACE VIEW `{dataset}.v_pipeline_runs_daily`
OPTIONS (description = "One row per UTC day since the cloud schedule started: coverage, outcomes and row counts.")
AS
WITH params AS (
  SELECT
    -- The hourly cloud schedule was enabled in this hour (DECISIONS.md no. 65). Earlier rows are
    -- manual runs and failure tests, not part of the schedule.
    TIMESTAMP "2026-12-23 14:00:00+00" AS schedule_start,
    -- Only hours before the current one count: the current hour's run may still be going.
    TIMESTAMP_TRUNC(CURRENT_TIMESTAMP(), HOUR) AS window_end
),

days AS (
  SELECT
    day,
    -- One run is expected per hour of the day that falls inside [schedule_start, window_end).
    GREATEST(0, TIMESTAMP_DIFF(
      LEAST(TIMESTAMP(DATE_ADD(day, INTERVAL 1 DAY)), window_end),
      GREATEST(TIMESTAMP(day), schedule_start),
      HOUR
    )) AS expected_runs
  FROM params, UNNEST(GENERATE_DATE_ARRAY(DATE(schedule_start), DATE(window_end))) AS day
),

runs AS (
  SELECT
    DATE(started_at) AS day,
    TIMESTAMP_TRUNC(started_at, HOUR) AS run_hour,
    status,
    inserted,
    updated,
    unchanged,
    valid_records,
    rejected_records,
    quality_warnings,
    TIMESTAMP_DIFF(finished_at, started_at, SECOND) AS run_seconds
  FROM `{dataset}.pipeline_runs`, params
  WHERE started_at >= schedule_start AND started_at < window_end
)

SELECT
  days.day,
  days.expected_runs,
  -- An hour counts once even if a manual run happened in it too.
  COUNT(DISTINCT IF(runs.status = "ok", runs.run_hour, NULL)) AS hours_with_successful_run,
  SAFE_DIVIDE(COUNT(DISTINCT IF(runs.status = "ok", runs.run_hour, NULL)), days.expected_runs) AS coverage,
  COUNTIF(runs.status = "ok") AS successful_runs,
  -- A failed execution is retried once, so one failed hour can show 2 failed runs.
  COUNTIF(runs.status = "failed") AS failed_runs,
  IFNULL(SUM(runs.inserted), 0) AS inserted,
  IFNULL(SUM(runs.updated), 0) AS updated,
  IFNULL(SUM(runs.unchanged), 0) AS unchanged,
  IFNULL(SUM(runs.valid_records), 0) AS valid_records,
  IFNULL(SUM(runs.rejected_records), 0) AS rejected_records,
  COUNTIF(ARRAY_LENGTH(runs.quality_warnings) > 0) AS runs_with_quality_warnings,
  -- Time inside the pipeline code, without the container start-up.
  ROUND(AVG(runs.run_seconds), 1) AS avg_run_seconds
FROM days
LEFT JOIN runs ON runs.day = days.day
GROUP BY days.day, days.expected_runs
