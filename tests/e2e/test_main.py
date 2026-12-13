import dataclasses

import psycopg
import pytest

from src.bmkg_pipeline import main as pipeline
from src.bmkg_pipeline import warehouse
from src.bmkg_pipeline.extract import ExtractError
from tests.helpers import payload, record


def feeds(**overrides) -> dict:
    """What each feed returns in a run: a payload, or an exception to raise."""
    quake = record()
    other = record(DateTime="2025-01-10T04:30:00+00:00")
    return {"autogempa": payload(quake, single=True), "gempaterkini": payload(quake, other),
            "gempadirasakan": payload(other), **overrides}


@pytest.fixture
def run_pipeline(test_config, db, tmp_path, monkeypatch):
    def run(responses: dict):
        raw = tmp_path / "raw"
        cfg = dataclasses.replace(test_config, raw_data_dir=str(raw))

        def fake_fetch(feed_name, base_url):
            outcome = responses[feed_name]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        monkeypatch.setattr(pipeline, "load_config", lambda: cfg)
        monkeypatch.setattr(pipeline, "setup_logging", lambda *args, **kwargs: None)
        monkeypatch.setattr(pipeline, "fetch_feed", fake_fetch)
        return pipeline.main(), sorted(raw.rglob("*.json"))

    return run


def test_successful_run_lands_loads_and_records(run_pipeline, fetch):
    exit_code, raw_files = run_pipeline(feeds())
    assert (exit_code, len(raw_files)) == (0, 3)
    assert fetch("SELECT count(*) FROM earthquakes") == [(2,)]
    assert fetch("SELECT status, inserted, valid_records FROM pipeline_runs") == [("ok", 2, 4)]


def test_one_failing_feed_does_not_stop_the_others(run_pipeline, fetch):
    exit_code, raw_files = run_pipeline(feeds(autogempa=ExtractError("down")))
    assert (exit_code, len(raw_files)) == (1, 2)
    assert fetch("SELECT count(*) FROM earthquakes") == [(2,)]
    assert fetch("SELECT status, failed_feeds FROM pipeline_runs") == [("failed", ["autogempa"])]


def test_bad_record_is_quarantined_without_failing_the_run(run_pipeline, fetch):
    exit_code, _ = run_pipeline(feeds(gempaterkini=payload(record(Magnitude="-3"))))
    assert exit_code == 0
    assert fetch("SELECT count(*) FROM quarantine") == [(1,)]
    assert fetch("SELECT cardinality(quality_warnings) FROM pipeline_runs") == [(1,)]


def test_database_down_fails_the_run_but_keeps_raw(run_pipeline, monkeypatch):
    def unreachable(cfg):
        raise psycopg.OperationalError("database is down")

    monkeypatch.setattr(warehouse, "connect", unreachable)
    exit_code, raw_files = run_pipeline(feeds())
    assert (exit_code, len(raw_files)) == (1, 3)
