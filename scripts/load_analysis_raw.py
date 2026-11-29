"""Load every raw snapshot into Postgres for the business-key analysis (not part of the pipeline).

Creates, in the local Postgres database:
  analysis_raw      table: one row per raw file, the JSON kept as-is (JSONB)
  analysis_records  view:  one row per earthquake record per snapshot (JSON flattened)

Both are rebuilt from scratch on every run. The queries that use them live in
sql/analysis/business_key_checks.sql; the method and results are in docs/business_key_analysis.md.

Run from the repository root, with Postgres up (docker compose up -d):
    .venv\\Scripts\\python.exe scripts\\load_analysis_raw.py
"""
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
from src.bmkg_pipeline.config import load_config  # noqa: E402  (needs REPO_ROOT on sys.path)

# Flatten the JSON in SQL (ELT style): "gempa" is a list in most feeds but a single object in
# autogempa, so the object is wrapped in a list first, then every element becomes a row.
FLATTEN_VIEW = """
CREATE VIEW analysis_records AS
SELECT
    r.feed,
    r.snapshot_at,
    r.file,
    g.rec ->> 'DateTime'    AS date_time,
    g.rec ->> 'Coordinates' AS coordinates,
    g.rec ->> 'Magnitude'   AS magnitude,
    g.rec ->> 'Kedalaman'   AS kedalaman,
    g.rec ->> 'Wilayah'     AS wilayah,
    g.rec ->> 'Potensi'     AS potensi,
    g.rec                   AS record
FROM analysis_raw AS r
CROSS JOIN LATERAL jsonb_array_elements(
    CASE jsonb_typeof(r.payload -> 'Infogempa' -> 'gempa')
        WHEN 'array' THEN r.payload -> 'Infogempa' -> 'gempa'
        ELSE jsonb_build_array(r.payload -> 'Infogempa' -> 'gempa')
    END
) AS g(rec)
"""


def read_snapshots(raw_dir: Path) -> list[tuple]:
    """Return one (feed, snapshot_at, file, payload) tuple per raw file.

    The feed and the snapshot time come from the path written by land.py:
    <raw_dir>/<feed>/<YYYY-MM-DD>/<HHMMSS>Z.json
    """
    rows = []
    for path in sorted(raw_dir.rglob("*.json")):
        feed = path.parent.parent.name
        snapshot_at = datetime.strptime(
            f"{path.parent.name} {path.stem}", "%Y-%m-%d %H%M%SZ"
        ).replace(tzinfo=timezone.utc)
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows.append((feed, snapshot_at, path.relative_to(raw_dir).as_posix(), Jsonb(payload)))
    return rows


def main() -> None:
    cfg = load_config()
    rows = read_snapshots(Path(cfg.raw_data_dir))

    with psycopg.connect(
        host=cfg.postgres_host, port=cfg.postgres_port, dbname=cfg.postgres_db,
        user=cfg.postgres_user, password=cfg.postgres_password,
    ) as conn:
        conn.execute("DROP VIEW IF EXISTS analysis_records")
        conn.execute("DROP TABLE IF EXISTS analysis_raw")
        conn.execute("CREATE TABLE analysis_raw (feed TEXT, snapshot_at TIMESTAMPTZ, file TEXT, payload JSONB)")
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO analysis_raw VALUES (%s, %s, %s, %s)", rows)
        conn.execute(FLATTEN_VIEW)

        print(f"files loaded: {len(rows)}")
        for feed, files, first, last in conn.execute(
            "SELECT feed, count(*), min(snapshot_at), max(snapshot_at) FROM analysis_raw GROUP BY feed ORDER BY feed"
        ):
            print(f"  {feed:<15} {files:>4} files  {first:%Y-%m-%d %H:%M} .. {last:%Y-%m-%d %H:%M} UTC")
        total = conn.execute("SELECT count(*) FROM analysis_records").fetchone()[0]
        print(f"rows in analysis_records: {total}")


if __name__ == "__main__":
    main()
