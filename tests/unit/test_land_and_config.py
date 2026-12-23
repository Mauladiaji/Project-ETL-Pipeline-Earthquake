import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.bmkg_pipeline import config
from src.bmkg_pipeline.land import land_raw

WIB = timezone(timedelta(hours=7))


def test_raw_file_is_partitioned_by_utc_ingest_date(tmp_path):
    path = land_raw("autogempa", {"a": 1}, str(tmp_path), datetime(2025, 1, 14, 1, 30, 5, tzinfo=WIB))
    assert path == tmp_path / "autogempa" / "2025-01-13" / "183005Z.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1}


def test_raw_file_is_never_overwritten(tmp_path):
    moment = datetime(2025, 1, 10, tzinfo=timezone.utc)
    path = land_raw("autogempa", {"a": 1}, str(tmp_path), moment)
    with pytest.raises(FileExistsError):
        land_raw("autogempa", {"a": 2}, str(tmp_path), moment)
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1}


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "../evil"])
def test_feed_name_cannot_escape_the_raw_folder(tmp_path, name):
    with pytest.raises(ValueError):
        land_raw(name, {}, str(tmp_path))


@pytest.mark.skipif(sys.platform != "win32", reason="backslash is only a path separator on Windows")
def test_feed_name_with_backslash_is_rejected_on_windows(tmp_path):
    with pytest.raises(ValueError):
        land_raw("..\\evil", {}, str(tmp_path))


SETTINGS = {
    "POSTGRES_HOST": "localhost", "POSTGRES_PORT": "5432", "POSTGRES_DB": "db", "POSTGRES_USER": "user",
    "POSTGRES_PASSWORD": "s3cret-value", "BMKG_BASE_URL": "https://x", "RAW_DATA_DIR": "data/raw",
    "LOG_LEVEL": "INFO",
}


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    """Point load_config at a temporary .env and keep the real environment untouched."""
    for name in [*SETTINGS, "WAREHOUSE", "GCP_PROJECT", "BQ_DATASET", "LOG_FORMAT"]:
        monkeypatch.setenv(name, "placeholder")  # remembers the original state for teardown
        monkeypatch.delenv(name)

    def write(**overrides):
        values = {**SETTINGS, **overrides}
        path = tmp_path / ".env"
        path.write_text("".join(f"{k}={v}\n" for k, v in values.items() if v is not None), encoding="utf-8")
        monkeypatch.setattr(config, "ENV_PATH", path)

    return write


def test_relative_raw_dir_is_anchored_to_the_repo(env_file):
    env_file()
    assert Path(config.load_config().raw_data_dir) == config.REPO_ROOT / "data" / "raw"


def test_log_format_defaults_to_text(env_file):
    env_file()
    assert config.load_config().log_format == "text"


def test_log_format_json_is_accepted(env_file):
    env_file(LOG_FORMAT="json")
    assert config.load_config().log_format == "json"


def test_unknown_log_format_fails_fast(env_file):
    env_file(LOG_FORMAT="xml")
    with pytest.raises(ValueError, match="LOG_FORMAT"):
        config.load_config()


def test_password_is_not_printed(env_file):
    env_file()
    assert "s3cret-value" not in repr(config.load_config())


def test_missing_setting_fails_fast(env_file):
    env_file(POSTGRES_DB=None)
    with pytest.raises(KeyError):
        config.load_config()


def test_environment_variables_are_enough_without_a_env_file(env_file, tmp_path, monkeypatch):
    env_file()
    monkeypatch.setattr(config, "ENV_PATH", tmp_path / "nope.env")  # as in a container
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)
    assert config.load_config().postgres_db == "db"


def test_environment_variable_wins_over_the_env_file(env_file, monkeypatch):
    env_file()
    monkeypatch.setenv("POSTGRES_HOST", "postgres")
    assert config.load_config().postgres_host == "postgres"


def test_bigquery_needs_no_postgres_settings_and_keeps_the_gs_address(env_file):
    env_file(
        WAREHOUSE="bigquery", GCP_PROJECT="my-project", BQ_DATASET="bmkg", RAW_DATA_DIR="gs://my-bucket",
        POSTGRES_HOST=None, POSTGRES_PORT=None, POSTGRES_DB=None, POSTGRES_USER=None, POSTGRES_PASSWORD=None,
    )
    cfg = config.load_config()
    assert (cfg.warehouse, cfg.gcp_project, cfg.bq_dataset) == ("bigquery", "my-project", "bmkg")
    assert cfg.raw_data_dir == "gs://my-bucket"  # not turned into a local path


def test_bigquery_without_a_project_fails_fast(env_file):
    env_file(WAREHOUSE="bigquery", BQ_DATASET="bmkg")
    with pytest.raises(KeyError):
        config.load_config()


def test_unknown_warehouse_is_refused(env_file):
    env_file(WAREHOUSE="bigqeury")
    with pytest.raises(ValueError):
        config.load_config()
