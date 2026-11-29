# Business key analysis

How the pipeline recognises "the same earthquake" across hourly pulls, and the evidence behind it.

## Why this analysis was needed

BMKG feeds have **no event ID**. They show a sliding window of recent earthquakes, so every hourly
pull returns mostly the same events again. To load them idempotently (`MERGE`: insert new events,
update revised ones, skip unchanged ones), the pipeline needs a **business key**: a set of fields
that identifies one earthquake.

A good business key must be:

| Property | Meaning | If it fails |
|---|---|---|
| **Stable** | The same earthquake keeps the same key value in every pull, even after a revision | A revised event is inserted again as a new row (duplicate) |
| **Unique** | Two different earthquakes never share a key value | One earthquake silently overwrites another (data loss) |

The surrogate primary key (`id`, decision no. 9) cannot play this role: the database assigns it, so
it says nothing about which real event a row is. The decision was therefore postponed until enough
hourly snapshots existed to observe how BMKG data actually behaves.

## Data

| | |
|---|---|
| Period | 2026-11-15 05:20 UTC to 2026-11-28 04:00 UTC (13 days) |
| Snapshots | 492 raw files (164 per feed: `autogempa`, `gempaterkini`, `gempadirasakan`) |
| Records | 5,084 (one per earthquake per snapshot) |
| Distinct earthquakes | 80 (distinct `DateTime`) |

Raw files were loaded as-is into Postgres (`analysis_raw`, JSONB) and flattened with SQL into the
view `analysis_records` (one row per earthquake per snapshot). See
[`scripts/load_analysis_raw.py`](../scripts/load_analysis_raw.py).

## Checks and results

All queries: [`sql/analysis/business_key_checks.sql`](../sql/analysis/business_key_checks.sql).
All feeds are analysed together, because they all load into one table: the key must also recognise
the same earthquake reported by two different feeds.

| # | Question | Result |
|---|---|---|
| 1 | For the same `DateTime`, did magnitude, depth or coordinates ever change? | **No.** 0 of 80 earthquakes changed |
| 2 | Does one snapshot ever list the same `DateTime` twice (or two earthquakes share one)? | **No.** 0 rows |
| 3 | Was `DateTime` itself ever revised? | **No.** 20 pairs of earthquakes less than 10 minutes apart; all 20 appeared together in the same snapshot, so all are distinct events |
| 4 | Are values identical when one earthquake appears in several feeds? | **Yes**, except the free-text `Wilayah` wording. 31 of 80 earthquakes appeared in 2 or 3 feeds |

### How check 3 works

A revised `DateTime` would look like two different timestamps, very close together, that **never
appear in the same snapshot**: the corrected entry replaces the old one. Two real earthquakes close
in time, on the other hand, are listed side by side. Check 2 confirms that BMKG never lists the same
earthquake twice in one snapshot, so "listed together" reliably means "two different earthquakes".

Example (a swarm north of Ruteng, Flores, on 2026-11-18): events at `04:55:54` and `04:56:31`, 37
seconds apart, appear together in every `gempadirasakan` snapshot from 08:00 UTC, with different
magnitude (4.4 vs 4.0) and depth (5 km vs 12 km). Events at `04:55:54` and `04:57:28` even share the
exact same coordinates (`-8.17,120.51`).

## What the evidence implies

- `DateTime` was both **stable** and **unique** over the period, at full precision (seconds).
- Distinct earthquakes can be **seconds apart and at the same coordinates**, so the key must not
  round the timestamp, and coordinates alone cannot identify an event.
- No revision of any kind was observed, so how BMKG publishes a revision is still **unknown**.
  The design must not depend on it.

## Limitations

- 80 earthquakes over 13 days. Rare behaviours may not have occurred yet.
- Snapshot gaps while the collecting laptop was asleep: a revision made and replaced inside a gap
  would not be visible.
- These results describe BMKG behaviour in this period, not a guarantee for the future.

## Keeping the assumption honest

Check 3 doubles as a recurring **data quality check**: a pair of nearby events at the same place
with `seen_together = false` would be the first sign that BMKG revises `DateTime`, and that the key
needs revisiting.

## Decision

Recorded in [`DECISIONS.md`](../DECISIONS.md) ("Business key").
