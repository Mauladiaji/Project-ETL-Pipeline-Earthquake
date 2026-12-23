"""Step 6 - Log and alert: structured logging, one summary line per run."""
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
LOG_FORMATS = ("text", "json")


class JsonFormatter(logging.Formatter):
    """One JSON object per line. Cloud Logging reads `severity`, `message` and `time` from it,
    so log lines can be filtered by level there (DECISIONS.md no. 68)."""

    def format(self, record: logging.LogRecord) -> str:
        message = record.getMessage()
        if record.exc_info:
            # Keep the traceback inside the message: still one line once JSON-encoded.
            message += "\n" + self.formatException(record.exc_info)
        return json.dumps(
            {
                "severity": record.levelname,
                "message": message,
                "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
                "logger": record.name,
            },
            ensure_ascii=False,
        )


def setup_logging(level: str = "INFO", log_dir: str | None = None, log_format: str = "text") -> None:
    """Configure the root logger once: console always, plus a file when log_dir is given.

    log_format "text" is for people (local runs); "json" is for Cloud Logging. The log file is
    always text.
    """
    if log_format not in LOG_FORMATS:
        raise ValueError(f"Unknown log format '{log_format}'. Valid formats: {list(LOG_FORMATS)}")

    # Every module logger reports to the root logger, so configuring it once is enough.
    root = logging.getLogger()

    # Turn the level name (e.g. "INFO") into its number; fail loudly on an unknown name.
    level_names = logging.getLevelNamesMapping()
    level_name = level.upper()
    if level_name not in level_names:
        raise ValueError(f"Unknown log level '{level}'. Valid levels: {sorted(level_names)}")
    root.setLevel(level_names[level_name])

    # Remove old handlers so calling this twice does not print every line twice.
    root.handlers.clear()

    # Text formatter with timestamps in UTC; the console uses JSON instead when asked to.
    text_formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)
    text_formatter.converter = time.gmtime

    # Console handler: always on.
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(JsonFormatter() if log_format == "json" else text_formatter)
    root.addHandler(console_handler)

    # File handler: only when a log folder is given (e.g. unattended scheduled runs).
    if log_dir is not None:
        Path(log_dir).mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(Path(log_dir) / "pipeline.log", encoding="utf-8")
        file_handler.setFormatter(text_formatter)
        root.addHandler(file_handler)
