"""Steps 3 and 4 applied to all payloads of one run.

Shared by main.py (live run) and backfill.py (replay), so both apply exactly the same rules.
No logging or I/O here: the caller decides what to report.
"""
from datetime import datetime

from .transform import transform_record
from .validate import validate_record


def records_of(payload: dict) -> list[dict]:
    """Return the earthquake records of a feed payload as a list.

    Most feeds hold a list of records, but "autogempa" holds a single object.
    A KeyError here means BMKG changed the structure: let it surface (fail hard).
    """
    records = payload["Infogempa"]["gempa"]
    return records if isinstance(records, list) else [records]


def process_run(
    payloads: dict[str, dict], ingested_at: datetime
) -> tuple[list[dict], list[dict], list[tuple[str, int, int, int]]]:
    """Validate and transform one run.

    Returns (rows of all feeds, rejected items for quarantine,
    per-feed counts as (feed name, records, valid, rejected)).
    """
    rows: list[dict] = []
    rejected: list[dict] = []
    stats = []
    for feed_name, payload in payloads.items():
        records = records_of(payload)
        valid_before, rejected_before = len(rows), len(rejected)
        for record in records:
            reasons = validate_record(record)
            if reasons:
                rejected.append({
                    "source_feed": feed_name,
                    "ingested_at": ingested_at,
                    "record": record,
                    "reasons": reasons,
                })
            else:
                rows.append(transform_record(record, feed_name, ingested_at))
        stats.append((feed_name, len(records), len(rows) - valid_before, len(rejected) - rejected_before))
    return rows, rejected, stats
