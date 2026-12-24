# BMKG Earthquake Pipeline

[![tests](https://github.com/Mauladiaji/Project-ETL-Pipeline-Earthquake/actions/workflows/tests.yml/badge.svg)](https://github.com/Mauladiaji/Project-ETL-Pipeline-Earthquake/actions/workflows/tests.yml)

BMKG, Indonesia's earthquake agency, publishes only its latest 15 events per feed and keeps no public
history of them. This pipeline reads the feeds every hour and builds the history that the source does not
keep: **one row per earthquake, with no duplicates, rebuildable from raw data at any time.**

**Stack:** Python, SQL, BigQuery, Cloud Run, Cloud Storage, Terraform, PostgreSQL, Docker, GitHub Actions

## Results

As of 24 December 2026:

| | |
|---|---|
| Earthquakes stored | **149**, from feeds that show 15 at a time |
| Duplicates | **0**, checked after every load |
| Hourly runs since the cloud schedule started (23 Dec) | **27 of 27 hours** succeeded |
| Rows written in those 27 hours | **3 inserted, 726 recognised as unchanged** |
| Full rebuild from raw data | 569 past runs replayed in **99 seconds** |
| Automated tests | **128** (123 run on every push, 5 need a cloud account) |

## Architecture

```mermaid
flowchart LR
    CS["Cloud Scheduler<br/>every hour"] --> JOB
    BMKG[("BMKG open data<br/>3 JSON feeds")] --> JOB["Cloud Run Job<br/>extract, land, validate,<br/>transform, load, observe"]
    JOB -- "1. untouched JSON" --> GCS[("Cloud Storage<br/>raw zone, write-once")]
    JOB -- "2. MERGE" --> BQ[("BigQuery<br/>earthquakes")]
    JOB -- rejected --> Q[("BigQuery<br/>quarantine")]
    JOB -- "run history" --> R[("BigQuery<br/>pipeline_runs")]
    GCS -. "rebuild" .-> BQ
    BQ --> V["Views for analysts<br/>and BI tools"]
    R --> V
    JOB -. "failed or missing run" .-> A["Cloud Monitoring<br/>email alert"]
```

The same code also runs locally on PostgreSQL in Docker, selected by one setting.

## The problem

Reading a "latest 15" list every hour raises four problems:

1. **Duplicates.** Almost every record has been seen before.
2. **Gaps.** An event that leaves the list while the job is down cannot be requested again.
3. **No event ID.** Nothing in the data says "this is the earthquake you saw an hour ago".
4. **Text everywhere.** Magnitude is `"5.2"`, depth is `"10 km"`, coordinates are `"-8.10,120.49"`.

## Key decisions

| Decision | Why | Trade-off |
|---|---|---|
| **Identify an earthquake by time, latitude and longitude** | 13 days of snapshots showed that these never changed for an event and never collided ([analysis](docs/business_key_analysis.md)) | If BMKG corrects a time or position, a second row appears. This is visible, unlike overwriting a different event |
| **Save the raw response before any processing** | A bug or a format change can never cost data; tables can be rebuilt after a fix | More storage, and a rebuild path to maintain |
| **An empty value never replaces a stored one** | One feed never sends the tsunami potential, and would have erased it | A value that BMKG removes on purpose stays |
| **Cloud Run Job and Scheduler instead of an orchestrator** | One hourly job with no dependencies does not need Airflow | No backfill interface or dependency graph |
| **Alerts live outside the pipeline** | A pipeline that cannot start cannot report its own failure | A missing run is noticed after 3 hours |

All 72 decisions, each with its alternatives and trade-off, are in [DECISIONS.md](DECISIONS.md).

## What broke, and what it taught

**Loads failed without a trace.** The local database was unreachable during several runs in December, and a
run that cannot reach the database cannot record its own failure. No earthquakes were lost, because the raw
files had already been saved, and the tables were rebuilt from them. *Lesson: detect missing success from
outside, not only failures.*

**An "updated" count of 1, when nothing had changed.** A test showed that one feed's empty field could
overwrite a real value. My earlier analysis had not compared that field. *Lesson: a conclusion covers only
the fields that were checked.*

**Two earthquakes were recorded before they happened.** A laptop went to sleep in the middle of a run, so
the run's timestamp was almost three hours older than its data. *Lesson: check for impossible values, and
define what each timestamp means.*

More in [NOTES.md](NOTES.md).

## Using the data

Analysts read three tested views instead of the tables:

| View | One row per | Answers |
|---|---|---|
| [`v_earthquakes`](sql/bigquery/views/v_earthquakes.sql) | earthquake | Where, when, how strong, how deep |
| [`v_pipeline_runs_daily`](sql/bigquery/views/v_pipeline_runs_daily.sql) | day | Did every hour get a successful run? |
| [`v_data_health`](sql/bigquery/views/v_data_health.sql) | (single row) | Is the data unique and fresh right now? |

```sql
SELECT event_time_utc, magnitude, depth_km, region
FROM bmkg.v_earthquakes
ORDER BY magnitude DESC
LIMIT 3;
```

| event_time_utc | magnitude | depth_km | region |
|---|---|---|---|
| 2026-11-21 09:42:11 | 7.2 | 125 | 43 km BaratLaut MALUKUBRTDAYA |
| 2026-11-16 21:11:20 | 7.1 | 115 | 130 km BaratDaya MALUKUTENGGARA |
| 2026-12-18 07:06:49 | 6.8 | 98 | 102 km BaratLaut SABURAIJUA-NTT |

The feeds contain earthquakes of magnitude 5.0 and above, and smaller ones that people felt. The table is
therefore not a complete catalogue, and small earthquakes are under-represented.

## Try it

Requires Docker. This starts PostgreSQL, creates the tables and runs the pipeline once:

```bash
cp .env.example .env
docker compose run --rm --build pipeline
```

Setup without Docker, deployment to GCP, tests and the runbook are in [docs/running.md](docs/running.md).

## How it works

| Step | Module | What it does |
|---|---|---|
| Extract | `extract.py` | Calls 3 feeds; retries timeouts and server errors with exponential backoff |
| Land | `land.py` | Saves each response as received; files are never overwritten |
| Validate | `validate.py` | Checks required fields and ranges; bad records go to `quarantine` with their reasons |
| Transform | `transform.py` | Converts text to numbers and UTC timestamps |
| Load | `load.py`, `load_bigquery.py` | One `MERGE`: insert new, update revised, skip unchanged |
| Observe | `monitor.py` | Runs quality checks and records the run |

## Known limitations

- A corrected event time or position creates a second row. The time case is not detected automatically.
- The `MERGE` rules exist in two SQL dialects, and the BigQuery version is not tested in CI.
- HTTP 429 (too many requests) is not retried.
- The views are deployed by hand and can drift from the repository.

## Data source

Earthquake data: **BMKG (Badan Meteorologi, Klimatologi, dan Geofisika)**,
<https://www.bmkg.go.id/data/gempabumi>. The pipeline makes 3 requests per hour; BMKG allows 60 per minute.
