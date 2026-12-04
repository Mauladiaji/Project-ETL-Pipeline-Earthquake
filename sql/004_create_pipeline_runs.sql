-- 004: one row per live pipeline run, so run history can be queried instead of read from the log.
-- Written by main.py (see DECISIONS.md no. 45). A run that cannot reach the database leaves no row:
-- the gap itself is the signal.

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id               BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    started_at       TIMESTAMPTZ NOT NULL,                -- equals ingested_at of the run's rows and raw files
    finished_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    status           TEXT        NOT NULL CHECK (status IN ('ok', 'failed')),
    failed_feeds     TEXT[]      NOT NULL,                -- empty when every feed was fetched and landed
    valid_records    INTEGER     NOT NULL,
    rejected_records INTEGER     NOT NULL,
    inserted         INTEGER,                             -- NULL when the load failed
    updated          INTEGER,
    unchanged        INTEGER,
    quality_warnings TEXT[]      NOT NULL                 -- empty when every data quality check passed
);
