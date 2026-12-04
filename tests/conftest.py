"""Shared fixtures. Database tests run against a throw-away database, never the real one.

The test database is dropped and rebuilt from sql/*.sql once per session, so the tests always run
against the same schema the pipeline uses.
"""
import os

import psycopg
import pytest
from dotenv import dotenv_values
from psycopg import sql

from src.bmkg_pipeline.config import ENV_PATH, REPO_ROOT, Config
from src.bmkg_pipeline.load import connect

SCHEMA_FILES = sorted((REPO_ROOT / "sql").glob("*.sql"))  # sql/analysis/ is not part of the schema


def require_test_database_name(name: str) -> str:
    """Safety net: these tests drop and truncate, so they only accept a database ending in _test."""
    if not name.endswith("_test"):
        raise RuntimeError(f"Refusing to run database tests against '{name}': the name must end with '_test'")
    return name


def _test_config() -> Config:
    # .env is read without touching os.environ; real environment variables (CI) take precedence.
    settings = {**dotenv_values(ENV_PATH), **os.environ}
    return Config(
        postgres_host=settings.get("POSTGRES_HOST", "localhost"),
        postgres_port=int(settings.get("POSTGRES_PORT", "5432")),
        postgres_db=require_test_database_name(settings.get("POSTGRES_TEST_DB", "bmkg_test")),
        postgres_user=settings.get("POSTGRES_USER", ""),
        postgres_password=settings.get("POSTGRES_PASSWORD", ""),
        bmkg_base_url="https://bmkg.invalid/TEWS",  # tests never call BMKG
        raw_data_dir="unused",
        log_level="INFO",
    )


def _build_database(cfg: Config) -> None:
    maintenance = Config(**{**cfg.__dict__, "postgres_db": "postgres"})
    with connect(maintenance) as admin:
        admin.autocommit = True  # CREATE/DROP DATABASE cannot run inside a transaction
        name = sql.Identifier(cfg.postgres_db)
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(name))
    with connect(cfg) as conn:
        for path in SCHEMA_FILES:
            conn.execute(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def test_config() -> Config:
    cfg = _test_config()
    try:
        _build_database(cfg)
    except psycopg.OperationalError as exc:
        if os.environ.get("REQUIRE_DB"):  # set in CI: a missing database must fail, not skip
            raise
        pytest.skip(f"PostgreSQL is not reachable (docker compose up -d): {exc}")
    return cfg


@pytest.fixture
def db(test_config):
    """A connection to the test database with empty tables."""
    with connect(test_config) as conn:
        conn.execute("TRUNCATE earthquakes, quarantine, pipeline_runs RESTART IDENTITY")
        conn.commit()
        yield conn
        conn.rollback()


@pytest.fixture
def fetch(db):
    """Run a query on the test database and return all rows."""
    def run(query: str, params=None) -> list[tuple]:
        rows = db.execute(query, params).fetchall()
        db.commit()
        return rows

    return run
