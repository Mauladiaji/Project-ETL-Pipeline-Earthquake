from datetime import datetime, timezone

import pytest

from src.bmkg_pipeline.process import process_run, records_of
from src.bmkg_pipeline.transform import transform_record
from tests.helpers import INGESTED, payload, record


def test_text_record_becomes_typed_row():
    row = transform_record(record(), "gempaterkini", INGESTED)
    assert row["event_time_utc"] == datetime(2025, 1, 10, 3, 15, 3, tzinfo=timezone.utc)
    assert (row["latitude"], row["longitude"]) == (-8.10, 120.49)  # order: latitude first
    assert (row["magnitude"], row["depth_km"]) == (5.2, 10.0)
    assert (row["source_feed"], row["ingested_at"]) == ("gempaterkini", INGESTED)


def test_other_time_zone_is_converted_to_utc():
    row = transform_record(record(DateTime="2025-01-10T10:15:03+07:00"), "x", INGESTED)
    assert row["event_time_utc"].hour == 3
    assert row["event_time_utc"].utcoffset().total_seconds() == 0


@pytest.mark.parametrize("value", ["", "   ", None])
def test_blank_optional_text_becomes_none(value):
    row = transform_record(record(Wilayah=value, Potensi=value), "x", INGESTED)
    assert (row["region"], row["tsunami_potential"]) == (None, None)


def test_single_object_and_list_feeds_are_both_read():
    assert len(records_of(payload(record(), single=True))) == 1
    assert len(records_of(payload(record(), record()))) == 2


def test_changed_structure_fails_hard():
    with pytest.raises(KeyError):
        records_of({"Infogempa": {"quakes": []}})


def test_run_is_split_into_rows_and_rejected_items():
    rows, rejected, stats = process_run(
        {"gempaterkini": payload(record(), record(Magnitude="-3"))}, INGESTED
    )
    assert len(rows) == 1
    assert rejected[0]["source_feed"] == "gempaterkini"
    assert rejected[0]["reasons"]
    assert stats == [("gempaterkini", 2, 1, 1)]
