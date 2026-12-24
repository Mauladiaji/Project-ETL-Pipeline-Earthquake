# Running and operating the pipeline

Setup, deployment, tests and runbook. For what the project is and why, see the [README](../README.md).
All commands run from the repository root.

- [How to run](#how-to-run): Docker, GCP, or Python on the host
- [Running the tests](#running-the-tests)
- [Operating it](#operating-it)
- [One run in detail](#one-run-in-detail)
- [Design goals](#design-goals)
- [Engineering practices](#engineering-practices)
- [Known limitations](#known-limitations)
- [Project structure](#project-structure)
- [BMKG endpoints](#bmkg-endpoints)

## How to run

### Everything in Docker

Requirement: Docker.

```bash
cp .env.example .env                        # set a local password
docker compose run --rm --build pipeline
```

This starts PostgreSQL, applies `sql/0*.sql`, runs one pipeline cycle and exits with the pipeline's
exit code. Raw responses stay in `data/raw/` on your machine, the tables in a Docker volume. Each run
calls BMKG once per feed; please do not run it in a tight loop. To rebuild the tables from raw:

```bash
docker compose run --rm pipeline python -m src.bmkg_pipeline.backfill            # dry run
docker compose run --rm pipeline python -m src.bmkg_pipeline.backfill --commit
```

On Linux, `data/raw/` must be writable by UID 1000.

### On GCP

Requirements: a GCP project with billing, Terraform 1.9+, and Docker.

```bash
# once per project: a private, versioned bucket for the Terraform state (bucket names are global;
# the name is set in infra/versions.tf)
gcloud storage buckets create gs://bmkg-pipeline-tfstate --location us-central1 --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets update gs://bmkg-pipeline-tfstate --versioning

cd infra
cp terraform.tfvars.example terraform.tfvars   # project id, image tag, alert email
terraform init && terraform plan -out=plan.tfplan
terraform apply plan.tfplan
```

Build and push the image to the registry that `terraform output image_repository` prints, set
`image_tag` to its tag, and apply again. The schedule is created paused; set `scheduler_paused = false`
to start it. Create the reporting views with
`python -m src.bmkg_pipeline.views --project <project> --dataset bmkg`. Run once by hand with `gcloud run jobs execute bmkg-pipeline --region us-central1 --wait`.
Credentials come from Application Default Credentials; nothing secret is stored in the repository.

### Development setup (Python on the host)

Requirements: Python 3.12 and Docker (for PostgreSQL).

```bash
# 1. Configuration
cp .env.example .env                  # then set a local password

# 2. Local database
docker compose up -d                  # wait until `docker compose ps` shows "healthy"

# 3. Python environment
python -m venv .venv
source .venv/bin/activate             # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**4. Create the tables** (safe to run again):

```bash
for f in sql/0*.sql; do
  docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1' < "$f"
done
```

```powershell
# Windows PowerShell
Get-ChildItem sql\0*.sql | Sort-Object Name | ForEach-Object {
  Get-Content $_.FullName -Raw | docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1'
}
```

**5. Run one pipeline cycle** (calls BMKG once per feed; please do not run it in a tight loop):

```bash
python -m src.bmkg_pipeline.main
```

**6. Rebuild the tables from the raw zone** (optional):

```bash
python -m src.bmkg_pipeline.backfill            # dry run: rebuild, check, roll back
python -m src.bmkg_pipeline.backfill --commit   # keep the result if every check passes
```

For hourly runs on Windows, create a Task Scheduler task that starts `.venv\Scripts\python.exe`
with arguments `-m src.bmkg_pipeline.main` and "Start in" set to the repository folder.

## Running the tests

```bash
docker compose up -d                  # database tests need PostgreSQL
pip install -r requirements-dev.txt
python -m pytest
```

| Layer | Folder | What it covers |
|---|---|---|
| Unit | `tests/unit` | Validation, transformation, retry policy, raw zone, configuration, logging, reporting views. No database, no network |
| Integration | `tests/integration` | Idempotent `MERGE`, revisions, quarantine, backfill safety checks, quality checks |
| End to end | `tests/e2e` | Whole runs of `main`, with only BMKG faked |
| Cloud | `tests/cloud` | The same rules against real BigQuery and Cloud Storage, plus the reporting views, using a throw-away dataset and bucket. Skipped unless `BQ_TEST_PROJECT` is set |

Database tests run against a throw-away database (`bmkg_test`) that is rebuilt from `sql/` on
every session, and refuse to run against any database whose name does not end in `_test`.
Without a reachable PostgreSQL they are skipped locally; in CI they must run.

## Operating it

| Symptom | Meaning | Action |
|---|---|---|
| Run `failed`, `failed_feeds` filled | BMKG unreachable for that feed | Usually fixed by the next run; check the log if it repeats |
| `Load failed` in the log | Database down or rejecting data | Raw is already saved: fix, then backfill |
| Quality warning: event time with more than one row | Possibly a revised position | Compare the rows; review the business key |
| Quality warning: records quarantined | Bad data or a format change | Read `reasons` in `quarantine` |
| No rows in `pipeline_runs` for hours | Machine or database was off | Start it, then backfill |

## One run in detail

| # | Step | Module | What it does |
|---|---|---|---|
| 1 | Extract | `extract.py` | Calls the 3 feeds (10 s timeout). Timeouts, connection errors, 5xx and non-JSON bodies are tried up to 3 times with exponential backoff; 4xx is not retried |
| 2 | Land raw | `land.py` | Saves each response as-is to `<feed>/<YYYY-MM-DD>/<HHMMSS>Z.json` (UTC ingest time) in a local folder (`data/raw/`) or a Cloud Storage bucket, never overwritten |
| 3 | Validate | `validate.py` | Requires time, coordinates, magnitude and depth; checks ranges, region and that the time is not in the future |
| 4 | Transform | `transform.py` | Uses the ISO 8601 UTC `DateTime`, splits coordinates, turns `"10 km"` into a number, blank text into `NULL` |
| 5 | Load | `load.py`, `load_bigquery.py` | One `MERGE` on `(event_time_utc, latitude, longitude)`: insert new, update revised, skip unchanged. The PostgreSQL and BigQuery versions follow the same rules |
| 6 | Observe | `monitor.py` | Runs quality checks, records the run in `pipeline_runs`, sets the exit code |

All feeds are landed **before** any processing, so a bug or a change in BMKG's format cannot cost
raw data. One failing feed does not stop the others, but the run exits with code 1.

The local setup, with PostgreSQL in Docker Compose:

```mermaid
flowchart LR
    SCH["Windows Task Scheduler<br/>hourly"] --> EX
    BMKG[("BMKG Open Data<br/>3 JSON feeds")] --> EX["extract<br/>retry + backoff"]
    EX --> LAND["land"]
    LAND --> RAW[("data/raw<br/>untouched JSON")]
    LAND --> PROC["validate + transform"]
    RAW -. "backfill (replay)" .-> PROC
    PROC -- valid --> LOAD["load<br/>staging + MERGE"]
    PROC -- rejected --> QUAR[("quarantine")]
    LOAD --> EQ[("earthquakes")]
    LOAD --> MON["monitor<br/>quality checks"]
    MON --> RUNS[("pipeline_runs")]

    subgraph PG["PostgreSQL (Docker Compose)"]
        EQ
        QUAR
        RUNS
    end
```

## Design goals

| Goal | How it is measured | Status |
|---|---|---|
| Idempotent | Row count unchanged after 3 re-runs | Met, covered by tests |
| Incremental | New, updated and unchanged counted per run | Met, logged and stored in `pipeline_runs` |
| Resilient | Share of scheduled runs that succeed | 27 of 27 scheduled hours succeeded (23 to 24 Dec 2026); reported per day by `v_pipeline_runs_daily` |
| Replayable | Backfill from raw tested at least once | Met |
| Observable | An alert fires during a failure drill | Met for failed runs: an alert email arrived during a drill (23 Dec 2026). The "no successful run for 3 hours" alert has not been drilled yet |
| Low cost | Billing report shows $0 per month | Deployed 23 Dec 2026; the billing report is reviewed after the parallel run |

## Engineering practices

| Topic | How it is handled | Evidence |
|---|---|---|
| Idempotent load | Staging table plus one `MERGE` on a business key | Re-running the same input changes no rows ([tests](../tests/integration/test_load.py)) |
| Choosing a key without an ID | 13 days of snapshots (80 earthquakes) analysed with SQL before deciding | [Business key analysis](business_key_analysis.md) |
| Replay and backfill | Raw responses are kept untouched; tables can be rebuilt from them | 569 runs replayed into 146 earthquakes (23 Dec 2026) |
| Safe destructive operations | Backfill runs in one transaction, as a dry run by default, and commits only if its checks pass | [`backfill.py`](../src/bmkg_pipeline/backfill.py) |
| Data quality | Invalid records go to a quarantine table with reasons; checks run after each load | `quarantine`, `pipeline_runs` |
| Testing | Unit, integration and end-to-end tests, plus an image build, on every push | 128 tests (123 run without a cloud account), GitHub Actions |
| Packaging | One-shot, non-root container; configuration from environment variables, no secret in the image | [`Dockerfile`](../Dockerfile), [`docker-compose.yml`](../docker-compose.yml) |
| Infrastructure as code | Terraform: APIs, bucket, dataset, tables, job, schedule, alerts; every `apply` follows a reviewed `plan` | [`infra/`](../infra/) |
| Least privilege | The job runs as its own service account: it can create and read raw files but not overwrite or delete them; no key files | [`infra/main.tf`](../infra/main.tf) |
| One code base, two warehouses | `WAREHOUSE=postgres` or `bigquery`; the same validation and business rules behind one interface | [`warehouse.py`](../src/bmkg_pipeline/warehouse.py) |
| Alerting | Email when a run fails or no run succeeds for 3 hours, evaluated outside the pipeline | [`infra/alerts.tf`](../infra/alerts.tf) |
| Decisions | Every choice recorded with its alternative and trade-off | [DECISIONS.md](../DECISIONS.md) |

## Known limitations

- The local schedule depends on a laptop being on; gaps appear when it is off. The cloud schedule does not.
- A revised event **time** would create a second row and is not detected automatically.
- HTTP 429 is not retried; raw files are not written atomically; the log file is not rotated.
- The scheduled run uses the local virtual environment and working copy, not the container image.
- `migrate` re-applies every SQL file and keeps no record of what has been applied.
- The bucket that holds the Terraform state is created by hand, once, because a state cannot manage its own container.
- The `MERGE` rules exist twice (PostgreSQL and BigQuery); CI does not run the BigQuery SQL.
- Cloud logs carry a severity, but run counts are still inside the message text, not separate fields.
- Each cloud run spends about a minute starting the container before the code runs (cause not yet identified).

## Project structure

```
.
├── src/bmkg_pipeline/       # one module per step
│   ├── main.py              # orchestrates a single run
│   ├── config.py            # configuration from environment variables (.env optional)
│   ├── logging_setup.py     # console and file logging
│   ├── extract.py  land.py  validate.py  transform.py
│   ├── process.py           # validate + transform, shared by live runs and backfill
│   ├── load.py              # staging + MERGE, quarantine
│   ├── monitor.py           # quality checks and run history
│   ├── backfill.py          # rebuild the tables from raw
│   ├── warehouse.py         # one interface over PostgreSQL and BigQuery
│   ├── load_bigquery.py     # BigQuery version of load + monitor
│   ├── gcs.py               # raw zone in Cloud Storage
│   ├── backfill_bigquery.py # set-based rebuild for BigQuery
│   └── views.py             # creates the reporting views in BigQuery
├── sql/                     # PostgreSQL schema (numbered files)
│   ├── analysis/            # queries behind the business key
│   └── bigquery/views/      # reporting views for analysts and BI tools
├── infra/                   # Terraform for the cloud resources
├── tests/                   # unit, integration, end to end, cloud
├── docs/                    # this page and the business key analysis
├── scripts/                 # loader for the analysis tables
├── .github/workflows/       # CI
├── data/raw/                # local raw zone (git-ignored)
├── Dockerfile  .dockerignore
├── docker-compose.yml       # PostgreSQL, migrate and pipeline services
├── requirements.txt  requirements-dev.txt  pytest.ini  .env.example
├── DECISIONS.md             # every design choice, with its trade-off
└── NOTES.md                 # problems hit along the way
```

## BMKG endpoints

| Endpoint | Contents |
|---|---|
| `https://www.bmkg.go.id/publik/gempa` (feed `autogempa`) | Most recent earthquake (1 record) |
| `https://www.bmkg.go.id/publik/gempa/m5` (feed `gempaterkini`) | 15 most recent M5.0+ earthquakes |
| `https://www.bmkg.go.id/publik/gempa/dirasakan` (feed `gempadirasakan`) | 15 most recent earthquakes reported as felt |

No API key is required. BMKG's terms: credit BMKG as the source wherever the data is shown, and
stay below 60 requests per minute per IP (this pipeline makes 3 per hour).
