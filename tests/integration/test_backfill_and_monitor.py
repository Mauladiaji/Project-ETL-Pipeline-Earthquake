from datetime import timedelta

import pytest

from src.bmkg_pipeline import backfill
from src.bmkg_pipeline.land import land_raw
from src.bmkg_pipeline.load import load_earthquakes
from src.bmkg_pipeline.monitor import check_quality, record_run
from tests.helpers import INGESTED, payload, record, row

SECOND_RUN = INGESTED + timedelta(hours=1)
SNAPSHOT = "SELECT event_time_utc, magnitude, ingested_at, source_feed FROM earthquakes ORDER BY 1"


@pytest.fixture
def raw_zone(tmp_path):
    """Two runs: an earthquake is revised from 5.2 to 5.4, and a second one appears."""
    land_raw("gempaterkini", payload(record(Magnitude="5.2")), str(tmp_path), INGESTED)
    new_quake = record(DateTime="2025-01-10T04:30:00+00:00")
    land_raw("gempaterkini", payload(record(Magnitude="5.4"), new_quake), str(tmp_path), SECOND_RUN)
    return tmp_path


def test_rebuild_replays_history_in_order(db, fetch, raw_zone):
    assert backfill.rebuild(db, raw_zone, commit=True) == []
    first = fetch("SELECT magnitude::float, ingested_at FROM earthquakes ORDER BY event_time_utc")[0]
    assert first == (5.4, INGESTED)  # latest value, first sighting


def test_rebuild_twice_gives_the_same_table(db, fetch, raw_zone):
    backfill.rebuild(db, raw_zone, commit=True)
    once = fetch(SNAPSHOT)
    backfill.rebuild(db, raw_zone, commit=True)
    assert fetch(SNAPSHOT) == once


def test_dry_run_keeps_nothing(db, fetch, raw_zone):
    assert backfill.rebuild(db, raw_zone, commit=False) == []
    assert fetch("SELECT count(*) FROM earthquakes") == [(0,)]


def test_rebuild_that_would_lose_an_earthquake_is_refused(db, fetch, raw_zone):
    load_earthquakes(db, [row(second=59)])  # not present in the raw zone
    assert "missing" in backfill.rebuild(db, raw_zone, commit=True)[0]
    assert fetch("SELECT count(*) FROM earthquakes") == [(1,)]


def test_replay_in_the_wrong_order_is_refused(db, fetch, raw_zone, monkeypatch):
    ordered = backfill.read_runs
    monkeypatch.setattr(backfill, "read_runs", lambda raw: list(reversed(ordered(raw))))
    assert backfill.rebuild(db, raw_zone, commit=True)
    assert fetch("SELECT count(*) FROM earthquakes") == [(0,)]


def test_unreadable_raw_file_changes_nothing(db, fetch, raw_zone):
    load_earthquakes(db, [row()])
    broken = raw_zone / "autogempa" / "2025-01-10" / "050000Z.json"
    broken.parent.mkdir(parents=True)
    broken.write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError, match="050000Z"):
        backfill.rebuild(db, raw_zone, commit=True)
    assert fetch("SELECT count(*) FROM earthquakes") == [(1,)]


def test_clean_table_raises_no_quality_warning(db):
    load_earthquakes(db, [row(), row(second=1)])
    assert check_quality(db, rejected_count=0) == []


def test_revised_position_and_rejections_raise_warnings(db):
    moved = {**row(), "latitude": -8.3}
    load_earthquakes(db, [row()])
    load_earthquakes(db, [moved])
    warnings = check_quality(db, rejected_count=2)
    assert len(warnings) == 2
    assert "more than one row" in warnings[0]


def test_run_history_is_recorded(db, fetch):
    record_run(db, {"started_at": INGESTED, "status": "failed", "failed_feeds": ["autogempa"],
                    "valid_records": 1, "rejected_records": 0, "inserted": None, "updated": None,
                    "unchanged": None, "quality_warnings": []})
    assert fetch("SELECT status, failed_feeds, inserted FROM pipeline_runs") == [("failed", ["autogempa"], None)]
