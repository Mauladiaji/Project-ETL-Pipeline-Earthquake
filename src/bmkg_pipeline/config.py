"""Loads and validates configuration from environment variables (optionally filled from .env)."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

from .gcs import is_gcs
from .logging_setup import LOG_FORMATS

# Repo root is two levels above this file: src/bmkg_pipeline/config.py -> repo/
REPO_ROOT = Path(__file__).parents[2]
ENV_PATH = REPO_ROOT / ".env"


@dataclass(frozen=True)
class Config:
    postgres_host: str
    postgres_port: int
    postgres_db: str
    postgres_user: str
    # repr=False keeps the password out of print(cfg) and log lines.
    postgres_password: str = field(repr=False)
    bmkg_base_url: str
    raw_data_dir: str  # an absolute path, or gs://bucket[/prefix] (see load_config)
    log_level: str
    warehouse: str = "postgres"  # "postgres" or "bigquery"
    gcp_project: str = ""
    bq_dataset: str = ""
    log_format: str = "text"  # "text" for people, "json" for Cloud Logging


def load_config() -> Config:
    """Read the settings from environment variables and return a Config object.

    A local .env file fills in variables that are not already set. It is optional: in a container
    or on a server the platform provides the variables (DECISIONS.md no. 51).
    """
    # Does nothing when there is no .env file; existing environment variables win.
    load_dotenv(dotenv_path=ENV_PATH)

    warehouse = os.environ.get("WAREHOUSE", "postgres")
    if warehouse not in ("postgres", "bigquery"):
        raise ValueError(f"WAREHOUSE must be 'postgres' or 'bigquery', not {warehouse!r}")

    # Only the chosen warehouse needs its settings.
    # os.environ[...] raises KeyError with the variable name if one is missing (fail fast).
    if warehouse == "postgres":
        settings = {
            "postgres_host": os.environ["POSTGRES_HOST"],
            "postgres_port": int(os.environ["POSTGRES_PORT"]),  # .env values are text
            "postgres_db": os.environ["POSTGRES_DB"],
            "postgres_user": os.environ["POSTGRES_USER"],
            "postgres_password": os.environ["POSTGRES_PASSWORD"],
        }
    else:
        settings = {
            "postgres_host": "", "postgres_port": 0, "postgres_db": "",
            "postgres_user": "", "postgres_password": "",
            "gcp_project": os.environ["GCP_PROJECT"],
            "bq_dataset": os.environ["BQ_DATASET"],
        }

    # A relative path like "data/raw" depends on the folder the program is started from.
    # Anchor it to the repo root so data always lands in the same place; an absolute
    # path or a gs:// address is used as given.
    raw_data_dir = os.environ["RAW_DATA_DIR"]
    if not is_gcs(raw_data_dir):
        path = Path(raw_data_dir)
        raw_data_dir = str(path if path.is_absolute() else REPO_ROOT / path)

    log_format = os.environ.get("LOG_FORMAT", "text")
    if log_format not in LOG_FORMATS:
        raise ValueError(f"LOG_FORMAT must be one of {list(LOG_FORMATS)}, not {log_format!r}")

    return Config(
        bmkg_base_url=os.environ["BMKG_BASE_URL"],
        raw_data_dir=raw_data_dir,
        log_level=os.environ["LOG_LEVEL"],
        log_format=log_format,
        warehouse=warehouse,
        **settings,
    )
