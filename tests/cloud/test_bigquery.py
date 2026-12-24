"""The same rules as the PostgreSQL integration tests, run against real BigQuery and Cloud Storage.

Skipped unless BQ_TEST_PROJECT is set (CI has no cloud credentials). It creates a throw-away dataset
and bucket in that project and deletes both; table definitions are copied from BQ_TEST_SOURCE
(default "bmkg", as created by infra/).

    BQ_TEST_PROJECT=your-project-id python -m pytest tests/cloud
"""
import os
import uuid
from datetime import timedelta

import pytest

from src.bmkg_pipeline import backfill_bigquery
from src.bmkg_pipeline.config import Config
from src.bmkg_pipeline.land import land_raw
from src.bmkg_pipeline.warehouse import open_warehouse
from tests.helpers import INGESTED, payload, record, row

PROJECT = os.environ.get("BQ_TEST_PROJECT")
SOURCE = os.environ.get("BQ_TEST_SOURCE", "bmkg")
pytestmark = pytest.mark.skipif(not PROJECT, reason="BQ_TEST_PROJECT is not set")


def config(dataset: str, raw: str = "unused") -> Config:
    return Config(
        postgres_host="", postgres_port=0, postgres_db="", postgres_user="", postgres_password="",
        bmkg_base_url="https://bmkg.invalid", raw_data_dir=raw, log_level="INFO",
        warehouse="bigquery", gcp_project=PROJECT, bq_dataset=dataset,
    )


@pytest.fixture(scope="module")
def client():
    from google.cloud import bigquery

    with bigquery.Client(project=PROJECT) as client:
        yield client


@pytest.fixture
def dataset(client):
    from google.cloud import bigquery

    name = f"bmkg_test_{uuid.uuid4().hex[:8]}"
    definition = bigquery.Dataset(f"{PROJECT}.{name}")
    definition.location = client.get_dataset(f"{PROJECT}.{SOURCE}").location
    definition.default_table_expiration_ms = 3_600_000  # safety net if the clean-up is skipped
    client.create_dataset(definition)
    try:
        for table in ("earthquakes", "quarantine", "pipeline_runs"):
            client.query(f"CREATE TABLE `{PROJECT}.{name}.{table}` LIKE `{PROJECT}.{SOURCE}.{table}`").result()
        yield name
    finally:
        client.delete_dataset(f"{PROJECT}.{name}", delete_contents=True, not_found_ok=True)


@pytest.fixture
def fetch(client, dataset):
    def run(query: str) -> list[tuple]:
        return [tuple(r.values()) for r in client.query(query.replace("{d}", f"{PROJECT}.{dataset}")).result()]

    return run


def test_merge_rules(dataset, fetch):
    with open_warehouse(config(dataset)) as target:
        first = [row("autogempa", potential=None), row("gempaterkini", potential=None),
                 row("gempadirasakan", potential="Felt only")]
        assert target.load_earthquakes(first) == {"inserted": 1, "updated": 0, "unchanged": 0}
        # Values from the highest-priority feed, the potential from the first feed that has one.
        assert fetch("SELECT region, tsunami_potential, LENGTH(quake_id) FROM `{d}.earthquakes`") == [
            ("seen by gempaterkini", "Felt only", 64)
        ]
        # Same again, but the potential is now missing: nothing changes.
        again = [row(potential=None)]
        assert target.load_earthquakes(again) == {"inserted": 0, "updated": 0, "unchanged": 1}
        revised = [row(magnitude=5.4, potential=None), row(second=1)]
        assert target.load_earthquakes(revised) == {"inserted": 1, "updated": 1, "unchanged": 0}

    assert fetch(
        "SELECT CAST(magnitude AS STRING), tsunami_potential FROM `{d}.earthquakes` ORDER BY event_time_utc LIMIT 1"
    ) == [("5.4", "Felt only")]


def test_quarantine_run_log_and_quality(dataset, fetch):
    rejected = [{"source_feed": "autogempa", "ingested_at": INGESTED, "record": {"Magnitude": "x"},
                 "reasons": ["bad magnitude"]}]
    moved = {**row(), "latitude": -8.2}  # same time, other position: the revision signal
    with open_warehouse(config(dataset)) as target:
        target.load_earthquakes([row(), moved])
        assert target.load_quarantine(rejected) == 1
        warnings = target.check_quality(len(rejected))
        target.record_run({
            "started_at": INGESTED, "status": "ok", "failed_feeds": [], "valid_records": 2,
            "rejected_records": 1, "inserted": 2, "updated": 0, "unchanged": 0, "quality_warnings": warnings,
        })

    assert len(warnings) == 2  # shared event time, quarantined record
    assert fetch("SELECT JSON_VALUE(record, '$.Magnitude'), reasons FROM `{d}.quarantine`") == [
        ("x", ["bad magnitude"])
    ]
    assert fetch("SELECT status, inserted, ARRAY_LENGTH(quality_warnings) FROM `{d}.pipeline_runs`") == [
        ("ok", 2, 2)
    ]


def test_backfill_rebuilds_from_raw_and_is_idempotent(dataset, fetch, tmp_path):
    first = record(Potensi="Felt")
    later = record(Magnitude="5.4", Potensi="", Wilayah="Renamed")
    for hour, quakes in enumerate([first, later]):
        moment = INGESTED + timedelta(hours=hour)
        land_raw("gempaterkini", payload(quakes), str(tmp_path), moment)
    land_raw("autogempa", payload(record(Magnitude="x"), single=True), str(tmp_path), INGESTED)
    cfg = config(dataset, str(tmp_path))
    state = (
        "SELECT CAST(magnitude AS STRING), tsunami_potential, region, ingested_at, quake_id "
        "FROM `{d}.earthquakes`"
    )

    assert backfill_bigquery.run(cfg, commit=False) == []
    assert fetch(state) == []  # a dry run publishes nothing

    assert backfill_bigquery.run(cfg, commit=True) == []
    rebuilt = fetch(state)
    assert [r[:4] for r in rebuilt] == [("5.4", "Felt", "Test area", INGESTED)]
    assert fetch("SELECT COUNT(*) FROM `{d}.quarantine`") == [(1,)]

    assert backfill_bigquery.run(cfg, commit=True) == []
    assert fetch(state) == rebuilt
    assert fetch("SELECT COUNT(*) FROM `{d}.quarantine`") == [(1,)]

    # A live load after the backfill recognises the same earthquake.
    with open_warehouse(cfg) as target:
        same_quake = row(second=3, magnitude=5.4, potential=None)  # record() is at 03:15:03
        assert target.load_earthquakes([same_quake]) == {"inserted": 0, "updated": 0, "unchanged": 1}


def test_reporting_views_compile_and_count_duplicates(client, dataset, fetch):
    from src.bmkg_pipeline import views

    views.create_views(client, PROJECT, dataset, views.view_files())
    # Two rows with the same business key but different ids: what the MERGE must never produce.
    fetch("""
        INSERT INTO `{d}.earthquakes`
          (quake_id, event_time_utc, latitude, longitude, magnitude, depth_km, source_feed, ingested_at)
        VALUES
          ('a', TIMESTAMP '2026-12-01 00:00:00+00', 1.5, 120.5, 5.1, 10, 'gempaterkini', TIMESTAMP '2026-12-01 00:30:00+00'),
          ('b', TIMESTAMP '2026-12-01 00:00:00+00', 1.5, 120.5, 5.1, 10, 'gempaterkini', TIMESTAMP '2026-12-01 01:00:00+00')
    """)
    assert fetch("SELECT earthquakes, duplicate_business_keys, duplicate_quake_ids FROM `{d}.v_data_health`") == [(2, 1, 0)]
    first = fetch("""SELECT magnitude_band, depth_class, lat_long, minutes_to_ingest, seen_live
                     FROM `{d}.v_earthquakes` WHERE quake_id = 'a'""")
    assert first == [("M5-5.9", "1 shallow (<70 km)", "1.5,120.5", 30, False)]
    days = fetch("SELECT COUNT(*), COUNTIF(expected_runs NOT BETWEEN 0 AND 24) FROM `{d}.v_pipeline_runs_daily`")
    assert days[0][0] >= 1 and days[0][1] == 0


def test_raw_zone_in_cloud_storage():
    from google.cloud import storage

    from src.bmkg_pipeline import backfill

    client = storage.Client(project=PROJECT)
    bucket = client.create_bucket(f"{PROJECT}-test-{uuid.uuid4().hex[:8]}", location="us-central1")
    try:
        uri = f"gs://{bucket.name}/raw"
        land_raw("autogempa", {"a": 1}, uri, INGESTED)
        with pytest.raises(FileExistsError):
            land_raw("autogempa", {"a": 2}, uri, INGESTED)
        runs = backfill.read_runs(uri)
        assert runs[0][0] == INGESTED
        assert backfill._read_payloads(runs[0][1]) == {"autogempa": {"a": 1}}
    finally:
        bucket.delete(force=True)
        client.close()
