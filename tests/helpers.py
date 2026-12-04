"""Small builders for test data. All event times are in the past, so they never look "in the future"."""
from datetime import datetime, timezone

INGESTED = datetime(2025, 1, 10, 4, 0, 0, tzinfo=timezone.utc)


def record(**overrides) -> dict:
    """A valid BMKG record (all values are text, as in the real feeds)."""
    base = {
        "DateTime": "2025-01-10T03:15:03+00:00",
        "Coordinates": "-8.10,120.49",
        "Magnitude": "5.2",
        "Kedalaman": "10 km",
        "Wilayah": "Test area",
        "Potensi": "Tidak berpotensi tsunami",
    }
    return {**base, **overrides}


def payload(*records: dict, single: bool = False) -> dict:
    """Wrap records like a BMKG response; "autogempa" holds a single object instead of a list."""
    return {"Infogempa": {"gempa": records[0] if single else list(records)}}


def row(feed: str = "gempaterkini", second: int = 0, magnitude: float = 5.2,
        potential: str | None = "Tidak berpotensi tsunami", ingested_at: datetime = INGESTED) -> dict:
    """A typed row as produced by transform_record; `second` makes it a different earthquake."""
    return {
        "event_time_utc": datetime(2025, 1, 10, 3, 15, second, tzinfo=timezone.utc),
        "latitude": -8.1,
        "longitude": 120.49,
        "magnitude": magnitude,
        "depth_km": 10.0,
        "region": f"seen by {feed}",
        "tsunami_potential": potential,
        "source_feed": feed,
        "ingested_at": ingested_at,
    }
