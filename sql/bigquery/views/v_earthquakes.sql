-- One row per earthquake, ready for analysts and BI tools (map, per day, magnitude, depth).
-- `{dataset}` is replaced with project.dataset by `python -m src.bmkg_pipeline.views`.
CREATE OR REPLACE VIEW `{dataset}.v_earthquakes`
OPTIONS (description = "One row per earthquake with analysis-ready fields. Source: BMKG.")
AS
SELECT
  quake_id,
  event_time_utc,
  DATE(event_time_utc) AS event_date_utc,
  DATETIME(event_time_utc, "Asia/Jakarta") AS event_time_wib,
  latitude,
  longitude,
  -- BI tools such as Looker Studio read a location as "latitude,longitude" text.
  CONCAT(CAST(latitude AS STRING), ",", CAST(longitude AS STRING)) AS lat_long,
  magnitude,
  -- Labels sort correctly as text, so charts need no extra sort field.
  CASE
    WHEN magnitude < 4 THEN "M0-3.9"
    WHEN magnitude < 5 THEN "M4-4.9"
    WHEN magnitude < 6 THEN "M5-5.9"
    ELSE "M6+"
  END AS magnitude_band,
  depth_km,
  -- The usual seismology depth classes.
  CASE
    WHEN depth_km < 70 THEN "1 shallow (<70 km)"
    WHEN depth_km < 300 THEN "2 intermediate (70-299 km)"
    ELSE "3 deep (300+ km)"
  END AS depth_class,
  region,
  tsunami_potential,
  source_feed,
  ingested_at,
  -- Minutes from the earthquake to the START of the first run that saw it (DECISIONS.md no. 70).
  -- Negative when the machine slept during that run: 2 rows, 9 Dec 2026.
  TIMESTAMP_DIFF(ingested_at, event_time_utc, MINUTE) AS minutes_to_ingest,
  -- False for earthquakes that were already in BMKG's 15-item window when the pipeline first ran:
  -- their minutes_to_ingest says nothing about the pipeline.
  event_time_utc >= MIN(ingested_at) OVER () AS seen_live
FROM `{dataset}.earthquakes`
