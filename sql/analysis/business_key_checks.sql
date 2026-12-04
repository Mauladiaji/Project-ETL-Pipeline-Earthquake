-- Business-key analysis: is BMKG "DateTime" stable and unique enough to identify an earthquake?
-- Runs against analysis_records, built by scripts/load_analysis_raw.py.
-- Method, results and limitations: docs/business_key_analysis.md
--
-- Every check is a standalone statement. Expected results are those observed on
-- 2026-11-15 .. 2026-11-28 (492 snapshot files, 5,084 records, 80 earthquakes).


-- Check 0 - sanity: rows per feed.
SELECT feed, count(*) AS records, count(DISTINCT snapshot_at) AS snapshots
FROM analysis_records
GROUP BY feed
ORDER BY feed;


-- Check 1 - stability of the measured fields: for the same DateTime, did BMKG ever change
-- magnitude, depth or coordinates? All feeds are combined on purpose: the key must hold
-- across feeds, since they all load into one table. "Potensi" is NOT covered here: see check 5.
-- Expected: 0 rows (none of these three fields ever changed).
SELECT
    date_time,
    count(DISTINCT magnitude)   AS n_magnitude,
    count(DISTINCT kedalaman)   AS n_depth,
    count(DISTINCT coordinates) AS n_coordinates,
    count(*)                    AS n_sightings,   -- times seen, across all feeds and snapshots
    count(DISTINCT feed)        AS n_feeds
FROM analysis_records
GROUP BY date_time
HAVING count(DISTINCT magnitude) > 1
    OR count(DISTINCT kedalaman) > 1
    OR count(DISTINCT coordinates) > 1
ORDER BY date_time;


-- Check 2 - assumption behind check 3, and uniqueness of DateTime: does one snapshot of one
-- feed ever list the same DateTime twice? If not, two different DateTimes in the same list
-- are two different earthquakes, and no two distinct earthquakes shared a DateTime.
-- Expected: 0 rows.
SELECT feed, snapshot_at, date_time, count(*) AS n
FROM analysis_records
GROUP BY feed, snapshot_at, date_time
HAVING count(*) > 1;


-- Check 3 - stability of DateTime itself. A revised DateTime would look like two different
-- DateTimes, very close in time, that NEVER appear in the same snapshot (the new version
-- replaces the old one). Pairs that DID appear together are two real earthquakes.
-- Expected: every pair has seen_together = true (observed: 20 pairs, all true).
WITH event AS (
    SELECT date_time,
           min(coordinates) AS coordinates,   -- never changes per DateTime (check 1)
           min(wilayah)     AS wilayah        -- wording differs between feeds; any one is fine for reading
    FROM analysis_records
    GROUP BY date_time                         -- one row per earthquake
),
pairs AS (
    SELECT
        a.date_time AS time_a,
        b.date_time AS time_b,
        b.date_time::timestamptz - a.date_time::timestamptz AS time_gap,
        a.coordinates AS coord_a, b.coordinates AS coord_b,
        a.wilayah     AS wilayah_a, b.wilayah   AS wilayah_b
    FROM event AS a
    JOIN event AS b
      ON a.date_time < b.date_time                                                   -- each pair once
     AND b.date_time::timestamptz - a.date_time::timestamptz < interval '10 minutes'
)
SELECT
    p.*,
    EXISTS (
        SELECT 1
        FROM analysis_records AS x
        JOIN analysis_records AS y
          ON x.feed = y.feed                   -- same list
         AND x.snapshot_at = y.snapshot_at     -- at the same moment
        WHERE x.date_time = p.time_a
          AND y.date_time = p.time_b
    ) AS seen_together
FROM pairs AS p
ORDER BY seen_together, time_gap;               -- candidates for a revision (false) first


-- Check 4 - consistency across feeds: an earthquake seen in several feeds has the same magnitude,
-- depth and coordinates (covered by check 1, which already combines all feeds). This query shows
-- how many earthquakes appear in more than one feed. "Wilayah" wording and "Potensi" do differ.
SELECT n_feeds, count(*) AS earthquakes
FROM (
    SELECT date_time, count(DISTINCT feed) AS n_feeds
    FROM analysis_records
    GROUP BY date_time
) AS t
GROUP BY n_feeds
ORDER BY n_feeds;


-- Check 5a - "Potensi" (tsunami potential): which feeds carry it?
-- Observed: gempadirasakan never does (0 of 2,460); the other two always do.
SELECT feed, count(*) AS records, count(potensi) AS with_potensi
FROM analysis_records
GROUP BY feed
ORDER BY feed;


-- Check 5b - did "Potensi" change over time within one feed?
-- Observed: 3 earthquakes in autogempa.
SELECT feed, date_time, count(DISTINCT potensi) AS versions
FROM analysis_records
GROUP BY feed, date_time
HAVING count(DISTINCT potensi) > 1
ORDER BY date_time;


-- Check 5c - earthquakes whose non-empty "Potensi" differs between rows (count ignores NULL).
-- Observed: 5.
SELECT count(*) AS earthquakes_with_differing_potensi
FROM (
    SELECT date_time
    FROM analysis_records
    GROUP BY date_time
    HAVING count(DISTINCT potensi) > 1
) AS t;


-- Detail helper - inspect one pair from check 3 (replace the two DateTimes).
-- Look for rows with the same feed and snapshot_at but different date_time.
SELECT feed, snapshot_at, date_time, coordinates, magnitude, kedalaman
FROM analysis_records
WHERE date_time IN ('2026-11-18T04:55:54+00:00', '2026-11-18T04:56:31+00:00')
ORDER BY snapshot_at, feed;
