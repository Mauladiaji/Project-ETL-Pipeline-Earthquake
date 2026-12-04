from datetime import timedelta

import psycopg
import pytest

from src.bmkg_pipeline.load import load_earthquakes, load_quarantine
from tests.conftest import require_test_database_name
from tests.helpers import INGESTED, row

LATER = INGESTED + timedelta(hours=1)


def test_database_tests_refuse_the_real_database():
    with pytest.raises(RuntimeError):
        require_test_database_name("bmkg")


def test_rerunning_the_same_input_changes_nothing(db, fetch):
    rows = [row(), row(second=1)]
    assert load_earthquakes(db, rows) == {"inserted": 2, "updated": 0, "unchanged": 0}
    for _ in range(3):
        assert load_earthquakes(db, rows) == {"inserted": 0, "updated": 0, "unchanged": 2}
    assert fetch("SELECT count(*) FROM earthquakes") == [(2,)]


def test_revision_updates_the_row_and_keeps_the_first_ingest_time(db, fetch):
    load_earthquakes(db, [row(magnitude=5.2)])
    assert load_earthquakes(db, [row(magnitude=5.4, ingested_at=LATER)])["updated"] == 1
    assert fetch("SELECT count(*), max(magnitude)::float, max(ingested_at) FROM earthquakes") == [(1, 5.4, INGESTED)]


def test_one_row_per_earthquake_with_feed_priority(db, fetch):
    counts = load_earthquakes(db, [row("autogempa"), row("gempadirasakan"), row("gempaterkini")])
    assert counts["inserted"] == 1
    assert fetch("SELECT source_feed FROM earthquakes") == [("gempaterkini",)]


def test_empty_potential_is_filled_from_a_lower_priority_feed(db, fetch):
    load_earthquakes(db, [row("gempadirasakan", potential=None), row("autogempa", potential="felt")])
    assert fetch("SELECT source_feed, tsunami_potential FROM earthquakes") == [("gempadirasakan", "felt")]


def test_empty_potential_never_overwrites_a_stored_value(db, fetch):
    load_earthquakes(db, [row("autogempa", potential="felt")])
    assert load_earthquakes(db, [row("gempadirasakan", potential=None)])["unchanged"] == 1
    assert fetch("SELECT tsunami_potential FROM earthquakes") == [("felt",)]


def test_database_rejects_a_duplicate_business_key(db):
    load_earthquakes(db, [row()])
    with pytest.raises(psycopg.errors.UniqueViolation):
        db.execute(
            "INSERT INTO earthquakes (event_time_utc, latitude, longitude, magnitude, depth_km, source_feed,"
            " ingested_at) SELECT event_time_utc, latitude, longitude, magnitude, depth_km, source_feed,"
            " ingested_at FROM earthquakes"
        )


def test_every_rejection_is_appended_to_quarantine(db, fetch):
    item = {"source_feed": "autogempa", "ingested_at": INGESTED, "record": {"Magnitude": "-3"},
            "reasons": ["a", "b"]}
    assert load_quarantine(db, [item]) == 1
    assert load_quarantine(db, [item]) == 1
    assert fetch("SELECT count(*), max(cardinality(reasons)), max(record ->> 'Magnitude') FROM quarantine") == [
        (2, 2, "-3")
    ]


def test_empty_input_does_nothing(db):
    assert load_earthquakes(db, []) == {"inserted": 0, "updated": 0, "unchanged": 0}
    assert load_quarantine(db, []) == 0
