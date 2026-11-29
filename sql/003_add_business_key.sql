-- 003: business key on earthquakes, see DECISIONS.md no. 22 and docs/business_key_analysis.md.
-- (event_time_utc, latitude, longitude) identifies one earthquake; load.py uses the same columns
-- in its MERGE ... ON clause. Safe to run again: the constraint is only added when missing.

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'earthquakes_event_time_utc_latitude_longitude_key'
          AND conrelid = 'earthquakes'::regclass
    ) THEN
        ALTER TABLE earthquakes
            ADD CONSTRAINT earthquakes_event_time_utc_latitude_longitude_key
            UNIQUE (event_time_utc, latitude, longitude);
    END IF;
END $$;
