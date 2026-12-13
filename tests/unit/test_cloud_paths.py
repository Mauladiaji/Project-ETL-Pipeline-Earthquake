"""The Cloud Storage and BigQuery paths, tested with stand-ins: no network and no credentials.

What the SQL does inside BigQuery cannot be checked here; see tests/cloud/.
"""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from google.api_core import exceptions

from src.bmkg_pipeline import backfill, gcs, load_bigquery, warehouse
from src.bmkg_pipeline.land import land_raw
from tests.helpers import INGESTED, row

MOMENT = datetime(2025, 1, 10, 3, 30, 5, tzinfo=timezone.utc)


class FakeStorage:
    """An in-memory bucket with the few calls gcs.py makes."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def bucket(self, name):
        return SimpleNamespace(blob=self._blob)

    def _blob(self, name):
        def upload(text, content_type=None, if_generation_match=None):
            if if_generation_match == 0 and name in self.objects:
                raise exceptions.PreconditionFailed("exists")
            self.objects[name] = text.encode("utf-8")

        return SimpleNamespace(
            name=name, upload_from_string=upload, download_as_bytes=lambda: self.objects[name]
        )

    def list_blobs(self, bucket, prefix=""):
        return [self._blob(name) for name in sorted(self.objects) if name.startswith(prefix)]


@pytest.fixture
def storage(monkeypatch):
    fake = FakeStorage()
    monkeypatch.setattr(gcs, "_client", lambda: fake)
    return fake


def test_split_uri_adds_one_slash_to_a_prefix():
    assert gcs.split_uri("gs://bucket") == ("bucket", "")
    assert gcs.split_uri("gs://bucket/raw/") == ("bucket", "raw/")


def test_land_to_cloud_storage_uses_the_local_layout(storage):
    uri = land_raw("autogempa", {"Wilayah": "é"}, "gs://bucket/raw", MOMENT)
    assert uri == "gs://bucket/raw/autogempa/2025-01-10/033005Z.json"
    assert json.loads(storage.objects["raw/autogempa/2025-01-10/033005Z.json"]) == {"Wilayah": "é"}


def test_cloud_raw_object_is_never_overwritten(storage):
    land_raw("autogempa", {"a": 1}, "gs://bucket", MOMENT)
    with pytest.raises(FileExistsError):
        land_raw("autogempa", {"a": 2}, "gs://bucket", MOMENT)
    assert json.loads(storage.objects["autogempa/2025-01-10/033005Z.json"]) == {"a": 1}


def test_a_storage_error_looks_like_a_disk_error(monkeypatch):
    def forbidden():
        raise exceptions.Forbidden("no access")

    monkeypatch.setattr(gcs, "_client", lambda: SimpleNamespace(bucket=lambda name: forbidden()))
    with pytest.raises(OSError):  # main.py treats it like a failed feed
        land_raw("autogempa", {}, "gs://bucket", MOMENT)


def test_backfill_groups_cloud_objects_into_runs(storage):
    for feed in ("autogempa", "gempaterkini"):
        land_raw(feed, {"feed": feed}, "gs://bucket/raw", MOMENT)
    land_raw("autogempa", {}, "gs://bucket/raw", MOMENT.replace(hour=4))
    storage.objects["raw/notes.txt"] = b"ignored"

    runs = backfill.read_runs("gs://bucket/raw")

    assert [sorted(files) for _, files in runs] == [["autogempa", "gempaterkini"], ["autogempa"]]
    assert backfill._read_payloads(runs[0][1])["gempaterkini"] == {"feed": "gempaterkini"}


class FakeBigQuery:
    """Records what would be sent to BigQuery."""

    def __init__(self, inserted=0, updated=0, error=None):
        self.stats = SimpleNamespace(inserted_row_count=inserted, updated_row_count=updated)
        self.error = error
        self.tables: set[str] = set()
        self.loads: list[tuple[str, list]] = []
        self.queries: list[str] = []

    def get_table(self, table_id):
        return SimpleNamespace(schema=[])

    def create_table(self, table):
        self.tables.add(f"{table.project}.{table.dataset_id}.{table.table_id}")

    def delete_table(self, table_id, not_found_ok=False):
        self.tables.discard(table_id)

    def load_table_from_json(self, rows, table_id, job_config=None):
        json.dumps(rows)  # a load job can only send JSON
        self.loads.append((table_id, rows))
        return SimpleNamespace(result=lambda: None)

    def query(self, sql):
        self.queries.append(sql)

        def result():
            if self.error:
                raise self.error
            return []

        return SimpleNamespace(result=result, dml_stats=self.stats)


def big_query(client) -> load_bigquery.BigQueryWarehouse:
    return load_bigquery.BigQueryWarehouse(client, "my-project", "bmkg")


def test_counts_come_from_distinct_earthquakes_not_rows():
    client = FakeBigQuery(inserted=1, updated=0)
    rows = [row("gempaterkini"), row("autogempa"), row("gempaterkini", second=1)]  # 2 earthquakes
    assert big_query(client).load_earthquakes(rows) == {"inserted": 1, "updated": 0, "unchanged": 1}
    assert client.tables == set()  # the staging table is gone


def test_numbers_and_times_are_sent_as_text():
    client = FakeBigQuery()
    big_query(client).load_earthquakes([row()])
    sent = client.loads[0][1][0]
    assert (sent["latitude"], sent["magnitude"]) == ("-8.10000", "5.20")
    assert sent["event_time_utc"] == "2025-01-10T03:15:00+00:00"


def test_no_rows_means_no_query():
    client = FakeBigQuery()
    assert big_query(client).load_earthquakes([]) == {"inserted": 0, "updated": 0, "unchanged": 0}
    assert client.queries == []


def test_staging_table_is_removed_when_the_merge_fails():
    client = FakeBigQuery(error=exceptions.BadRequest("broken"))
    with pytest.raises(exceptions.BadRequest):
        big_query(client).load_earthquakes([row()])
    assert client.tables == set()


def test_quarantined_records_keep_the_original_record_and_reasons():
    client = FakeBigQuery()
    item = {"source_feed": "autogempa", "ingested_at": INGESTED, "record": {"a": "b"}, "reasons": ["bad"]}
    assert big_query(client).load_quarantine([item]) == 1
    table_id, sent = client.loads[0]
    assert table_id == "my-project.bmkg.quarantine"
    assert (sent[0]["record"], sent[0]["reasons"]) == ({"a": "b"}, ["bad"])


@pytest.mark.parametrize("project, dataset", [("p; DROP", "bmkg"), ("p", "bmkg`; --")])
def test_names_that_would_change_the_sql_are_refused(project, dataset):
    with pytest.raises(ValueError):
        load_bigquery.BigQueryWarehouse(None, project, dataset)


def test_google_errors_become_load_errors(monkeypatch, test_cfg):
    client = FakeBigQuery(error=exceptions.ServiceUnavailable("down"))
    client.close = lambda: None
    monkeypatch.setattr(load_bigquery.bigquery, "Client", lambda project: client)
    with pytest.raises(warehouse.LoadError):
        with warehouse.open_warehouse(test_cfg) as target:
            target.load_earthquakes([row()])


@pytest.fixture
def test_cfg():
    return SimpleNamespace(warehouse="bigquery", gcp_project="my-project", bq_dataset="bmkg")
