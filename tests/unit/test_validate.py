from datetime import datetime, timedelta, timezone

import pytest

from src.bmkg_pipeline.validate import validate_record
from tests.helpers import record


def test_valid_record_has_no_reasons():
    assert validate_record(record()) == []


@pytest.mark.parametrize("field", ["DateTime", "Coordinates", "Magnitude", "Kedalaman"])
@pytest.mark.parametrize("value", [None, "", "   "])
def test_empty_required_field_is_reported_once(field, value):
    assert validate_record(record(**{field: value})) == [f"missing or empty: {field}"]


@pytest.mark.parametrize("override, expected", [
    ({"Magnitude": "N/A"}, "Magnitude is not a number"),
    ({"Magnitude": "nan"}, "Magnitude is not a number"),
    ({"Magnitude": "-1"}, "Magnitude below minimum"),
    ({"Magnitude": "11"}, "Magnitude above maximum"),
    ({"Kedalaman": "-5 km"}, "Kedalaman below minimum"),
    ({"Coordinates": "-8.10"}, "must look like"),
    ({"Coordinates": "40,120"}, "latitude outside"),
    ({"Coordinates": "-8,10"}, "longitude outside"),
    ({"DateTime": "10 Nov 2026"}, "not ISO 8601"),
])
def test_implausible_value_is_rejected_with_a_reason(override, expected):
    reasons = validate_record(record(**override))
    assert len(reasons) == 1
    assert expected in reasons[0]


def test_optional_fields_may_be_missing():
    minimal = {k: v for k, v in record().items() if k not in ("Wilayah", "Potensi")}
    assert validate_record(minimal) == []


def test_every_broken_rule_is_reported():
    assert len(validate_record(record(Magnitude="-1", Kedalaman="-5 km"))) == 2


@pytest.mark.parametrize("minutes_ahead, rejected", [(2, False), (10, True)])
def test_future_time_has_a_small_tolerance(minutes_ahead, rejected):
    moment = datetime.now(timezone.utc) + timedelta(minutes=minutes_ahead)
    assert bool(validate_record(record(DateTime=moment.isoformat()))) is rejected
