# The pipeline as a Cloud Run Job (start, run once, exit) and the schedule that starts it.

resource "google_cloud_run_v2_job" "pipeline" {
  name                = "bmkg-pipeline"
  location            = var.region
  deletion_protection = false # the job holds no data; it can be replaced at any time

  template {
    task_count = 1

    template {
      service_account = google_service_account.runtime.email
      max_retries     = 1      # loads are idempotent, so running again is safe
      timeout         = "300s" # BMKG retries alone can take about 100 s in the worst case

      containers {
        # The tag is the git commit the image was built from, so the running code is traceable.
        image = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.pipeline.repository_id}/pipeline:${var.image_tag}"

        resources {
          limits = {
            cpu    = "1"
            memory = "512Mi"
          }
        }

        dynamic "env" {
          for_each = {
            WAREHOUSE     = "bigquery"
            GCP_PROJECT   = var.project_id
            BQ_DATASET    = google_bigquery_dataset.bmkg.dataset_id
            RAW_DATA_DIR  = "gs://${google_storage_bucket.raw.name}"
            BMKG_BASE_URL = "https://www.bmkg.go.id/publik"
            LOG_LEVEL     = "INFO"
            LOG_FORMAT    = "json" # one JSON object per line, so Cloud Logging knows each line's severity
          }
          content {
            name  = env.key
            value = env.value
          }
        }
      }
    }
  }

  depends_on = [google_project_service.apis]
}

# The scheduler has its own identity, allowed to start this one job and nothing else.
resource "google_service_account" "scheduler" {
  account_id   = "pipeline-scheduler"
  display_name = "Starts the BMKG pipeline job"

  depends_on = [google_project_service.apis]
}

resource "google_cloud_run_v2_job_iam_member" "scheduler_invoker" {
  name     = google_cloud_run_v2_job.pipeline.name
  location = google_cloud_run_v2_job.pipeline.location
  role     = "roles/run.invoker"
  member   = google_service_account.scheduler.member
}

resource "google_cloud_scheduler_job" "hourly" {
  name      = "bmkg-pipeline-hourly"
  region    = var.region
  schedule  = "0 * * * *" # same minute as the local schedule, so the two can be compared
  time_zone = "Etc/UTC"
  paused    = var.scheduler_paused

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.pipeline.name}:run"

    oauth_token {
      service_account_email = google_service_account.scheduler.email
    }
  }

  depends_on = [google_cloud_run_v2_job_iam_member.scheduler_invoker]
}
