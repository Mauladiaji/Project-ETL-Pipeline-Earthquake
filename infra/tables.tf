# BigQuery tables: the same three tables as sql/001-004 for PostgreSQL, with these differences
# (DECISIONS.md no. 60 and 61):
#   - no auto-increment id; earthquakes.quake_id is a hash of the business key, set by the loader
#   - no unique constraint is enforced by BigQuery: the MERGE and the quality checks guard it
#   - clustered by time instead of partitioned
# "terraform destroy" refuses to drop these tables (deletion_protection is on by default).

resource "google_bigquery_table" "earthquakes" {
  dataset_id  = google_bigquery_dataset.bmkg.dataset_id
  table_id    = "earthquakes"
  description = "One row per earthquake"
  clustering  = ["event_time_utc"]

  schema = jsonencode([
    { name = "quake_id", type = "STRING", mode = "REQUIRED", description = "Hash of the business key: same earthquake, same id, also after a rebuild" },
    { name = "event_time_utc", type = "TIMESTAMP", mode = "REQUIRED" },
    { name = "latitude", type = "NUMERIC", precision = "8", scale = "5", mode = "REQUIRED" },
    { name = "longitude", type = "NUMERIC", precision = "8", scale = "5", mode = "REQUIRED" },
    { name = "magnitude", type = "NUMERIC", precision = "4", scale = "2", mode = "REQUIRED" },
    { name = "depth_km", type = "NUMERIC", precision = "6", scale = "2", mode = "REQUIRED" },
    { name = "region", type = "STRING", mode = "NULLABLE" },
    { name = "tsunami_potential", type = "STRING", mode = "NULLABLE" },
    { name = "source_feed", type = "STRING", mode = "REQUIRED" },
    { name = "ingested_at", type = "TIMESTAMP", mode = "REQUIRED", description = "First time the pipeline saw it" },
  ])
}

resource "google_bigquery_table" "quarantine" {
  dataset_id  = google_bigquery_dataset.bmkg.dataset_id
  table_id    = "quarantine"
  description = "Rejected records with the reasons, append-only"

  schema = jsonencode([
    { name = "source_feed", type = "STRING", mode = "REQUIRED" },
    { name = "ingested_at", type = "TIMESTAMP", mode = "REQUIRED" },
    { name = "record", type = "JSON", mode = "REQUIRED", description = "The record exactly as received" },
    { name = "reasons", type = "STRING", mode = "REPEATED" },
    { name = "rejected_at", type = "TIMESTAMP", mode = "NULLABLE", defaultValueExpression = "CURRENT_TIMESTAMP()" },
  ])
}

resource "google_bigquery_table" "pipeline_runs" {
  dataset_id  = google_bigquery_dataset.bmkg.dataset_id
  table_id    = "pipeline_runs"
  description = "One row per live pipeline run"

  schema = jsonencode([
    { name = "started_at", type = "TIMESTAMP", mode = "REQUIRED" },
    { name = "finished_at", type = "TIMESTAMP", mode = "NULLABLE", defaultValueExpression = "CURRENT_TIMESTAMP()" },
    { name = "status", type = "STRING", mode = "REQUIRED", description = "ok or failed" },
    { name = "failed_feeds", type = "STRING", mode = "REPEATED" },
    { name = "valid_records", type = "INTEGER", mode = "REQUIRED" },
    { name = "rejected_records", type = "INTEGER", mode = "REQUIRED" },
    { name = "inserted", type = "INTEGER", mode = "NULLABLE" },
    { name = "updated", type = "INTEGER", mode = "NULLABLE" },
    { name = "unchanged", type = "INTEGER", mode = "NULLABLE" },
    { name = "quality_warnings", type = "STRING", mode = "REPEATED" },
  ])
}
