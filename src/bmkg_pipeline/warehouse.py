"""One interface for steps 5 and 6, so main.py does not care which warehouse is configured.

PostgreSQL (local development, tests) and BigQuery (cloud) each implement it (DECISIONS.md no. 58).
Every database problem surfaces as LoadError.
"""
from contextlib import contextmanager

import psycopg

from .config import Config
from .load import connect, load_earthquakes, load_quarantine
from .monitor import check_quality, record_run


class LoadError(Exception):
    """The warehouse could not be reached or rejected the data."""


class PostgresWarehouse:
    def __init__(self, conn: psycopg.Connection):
        self.conn = conn

    def load_earthquakes(self, rows: list[dict]) -> dict[str, int]:
        return load_earthquakes(self.conn, rows)

    def load_quarantine(self, rejected: list[dict]) -> int:
        return load_quarantine(self.conn, rejected)

    def check_quality(self, rejected_count: int) -> list[str]:
        return check_quality(self.conn, rejected_count)

    def record_run(self, run: dict) -> None:
        record_run(self.conn, run)


@contextmanager
def open_warehouse(cfg: Config):
    """Yield the warehouse named by cfg.warehouse."""
    if cfg.warehouse == "bigquery":
        from .load_bigquery import open_bigquery  # needs the Google libraries

        with open_bigquery(cfg) as warehouse:
            yield warehouse
        return

    try:
        with connect(cfg) as conn:
            yield PostgresWarehouse(conn)
    except psycopg.Error as exc:
        raise LoadError(str(exc)) from exc
