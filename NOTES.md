# Notes

A running log of anything that broke, surprised me, or took longer than expected — written down
the moment it happens, not at the end of the project. These entries become the "What broke"
section of the portfolio write-up.

Format: date, what happened, what the cause turned out to be, how it was fixed.

---

## 2026-11-08 — Docker data directory filled the system disk

**What happened:** before any pipeline work, the environment audit showed drive `C:` had only
2.4 GB free, while Docker Desktop on WSL2 stores its entire disk image under
`C:\Users\<user>\AppData\Local\Docker`.

**Why it matters:** container images and database volumes only ever grow, and a WSL `.vhdx` file
does not shrink on its own. A full system disk means `docker compose up` fails halfway through,
or Windows itself starts misbehaving.

**Fix:** moved Docker Desktop's disk image location to a drive with free space before pulling the
PostgreSQL image.

**Lesson:** audit disk, RAM and tool versions *before* writing code, not after the first failure.

---

## 2026-11-08 — Open question: how does MERGE recognise the same earthquake?

**Context:** the primary key is an auto-increment surrogate ID (see DECISIONS.md). A surrogate ID
is assigned by the database, so the same earthquake arriving in two consecutive hourly pulls would
receive two different IDs.

**Problem:** the design goals require the pipeline to be idempotent (row count unchanged after
three re-runs). `MERGE` needs a condition to decide "this incoming record already exists". The
surrogate ID cannot provide that condition.

**To resolve before writing `load.py`:** decide what identifies an event for the `MERGE ... ON`
clause (for example a unique constraint on identifying fields), and test that it survives a
revision of the source data. Record the outcome in DECISIONS.md.

**Resolved 2026-11-29:** business key = (`event_time_utc`, `latitude`, `longitude`), DECISIONS.md
no. 22. Evidence from 13 days of snapshots in `docs/business_key_analysis.md`. No revision of the
key fields was observed in that period, so "survives a revision" is covered by a post-load duplicate check rather
than by observation.

---

## 2026-12-04 — A load reported "1 updated" although nothing had been revised

**Context:** end-to-end test of `main.py` with the same BMKG payloads loaded twice, then with one
record altered.

**Cause:** `gempadirasakan` never sends `Potensi`. The feed priority picked its row over
`autogempa`, so an empty tsunami potential could replace a real value, and the value flipped when the
chosen feed changed. The business key analysis had claimed feeds were identical apart from
`Wilayah`, but never checked `Potensi`.

**Fix:** the `MERGE` takes the first non-empty potential across feeds and never overwrites a stored
value with NULL (DECISIONS.md no. 40); analysis document and queries corrected.

**Lesson:** an unexpected counter in a log is worth investigating, and a conclusion covers only the
fields that were actually checked.

---

## 2026-12-13 — BMKG moved its data addresses, and a false alarm while investigating it

**Context:** a cloud reachability test with `curl` returned `301 Moved Permanently` for
`data.bmkg.go.id/DataMKG/TEWS/autogempa.json` (with exit code 0).

**What happened:** BMKG moved the feeds to `www.bmkg.go.id/publik/...` and redirects the old
addresses. Data content and field names are unchanged.

**The false alarm:** the pipeline was first declared broken. Requests had been made with redirects
disabled, the redirect target was never opened, and a bot-protection page on the documentation site
was assumed to apply to the data too. The pipeline follows redirects and had kept working.

**Fix:** official addresses configured, path per feed in `extract.py`, redirects logged as warnings
(DECISIONS.md no. 55).

**Lessons:** reproduce with the real component before declaring an incident; check the content of a
response, not only the exit code; and the pipeline had followed a redirect silently, so the change
could have gone unnoticed until the old address disappeared.

---

## 2026-12-13 — The cloud test caught a schema mismatch the fakes could not

**What happened:** the unit tests for the BigQuery path used stand-ins and passed. The first run
against real BigQuery failed: loading rejected records into `quarantine` was refused because the load
job declared `source_feed` as nullable while the table (defined in Terraform) requires it.

**Cause:** the table schema was written down twice, once in Terraform and once in Python.

**Fix:** loads into permanent tables read the schema from the table itself (DECISIONS.md no. 62).
The cloud tests stay in the suite, skipped without credentials.

**Lesson:** a fake proves the logic around a service, not what the service accepts. Keep one
definition of a schema, and test against the real thing at least once.

---

## 2026-12-13 — Loads failed silently while the raw files kept piling up

**What happened:** rebuilding the tables from raw into BigQuery and comparing with the live PostgreSQL
table showed a few rows with later first-seen times and one missing tsunami potential. The log showed
why: PostgreSQL had been unreachable for several runs (8 and 9 Dec, then more between 14 and 19 Dec).
In addition the laptop ran only 8 to 14 of the 24 hourly runs on most days.

**Cause:** the pipeline writes raw first, so no raw data was lost, but a run that cannot reach the
database cannot record its own failure: `pipeline_runs` had no row at all for those hours, so a query
for `status = 'failed'` finds nothing. Hours when the machine was off leave no trace either.

**Fix:** the pipeline now also runs in the cloud, with alerts evaluated outside it (DECISIONS.md no.
66). The local tables can be repaired from raw with the backfill.

**Lesson:** a failure that the system cannot record has to be detected from outside, by absence
(no successful run for N hours) and not only by a failure row.

---

## 2026-12-23 — Reading raw files one by one made the rebuild take ten minutes

**What happened:** the first BigQuery backfill dry run took 10 minutes, of which the BigQuery work
was 15 seconds.

**Cause:** about 1,700 raw files were read from Cloud Storage one at a time, one network request each.
Locally the same loop is instant.

**Fix:** files are read 8 at a time, keeping the run order; the same rebuild takes 99 seconds.

**Lesson:** a loop that is free on a local disk is a latency problem against a remote store, and the
time grows with every hourly run. A rebuild is also the recovery time after an incident.

---

## 2026-12-24 — Two earthquakes were recorded before they happened

**What happened:** a check on the new `v_earthquakes` view expected no negative `minutes_to_ingest` and
found two, at -60 and -5 minutes. Both rows had the same `ingested_at`: 9 Dec, 11:02:13 UTC.

**Cause:** that local run started at 11:02:13 and its first request failed. The laptop then went to
sleep in the middle of the retry; the next log line is from 13:49:04, and the raw files were written at
13:49:08. `ingested_at` is taken once, at the start of the run, so it was almost three hours older than
the data, which already contained two newer earthquakes.

**Fix:** none to the data. The earthquakes themselves are correct, and `ingested_at` also names the raw
file each row came from, so changing it would break that link. Its meaning is now written down
(DECISIONS.md no. 70), and the cloud job does not run on a machine that sleeps.

**Lesson:** a timestamp needs a definition: "when the run started" and "when the data was fetched" are
usually seconds apart, until they are not. A check on an impossible value found what row counts and
duplicate checks could not.
