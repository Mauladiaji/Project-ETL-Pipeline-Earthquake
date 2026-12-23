# Email alerts, evaluated by Cloud Monitoring, outside the pipeline: they still work when the
# pipeline or its warehouse cannot report anything itself.

resource "google_monitoring_notification_channel" "email" {
  display_name = "BMKG pipeline owner"
  type         = "email"
  labels = {
    email_address = var.alert_email
  }

  depends_on = [google_project_service.apis]
}

locals {
  run_count_filter = join(" AND ", [
    "resource.type = \"cloud_run_job\"",
    "resource.labels.job_name = \"${google_cloud_run_v2_job.pipeline.name}\"",
    "metric.type = \"run.googleapis.com/job/completed_execution_count\"",
  ])
}

# 1. A run ran and failed (after its retry).
resource "google_monitoring_alert_policy" "run_failed" {
  display_name = "BMKG pipeline: a run failed"
  combiner     = "OR"

  conditions {
    display_name = "Failed execution"
    condition_threshold {
      filter          = "${local.run_count_filter} AND metric.labels.result = \"failed\""
      comparison      = "COMPARISON_GT"
      threshold_value = 0
      duration        = "0s"
      aggregations {
        alignment_period   = "300s"
        per_series_aligner = "ALIGN_SUM"
      }
    }
  }

  documentation {
    content = "Read the job's log in Cloud Logging. Raw files are kept, so data can be rebuilt with the backfill."
  }

  notification_channels = [google_monitoring_notification_channel.email.id]
}

# 2. Nothing succeeded for three hours: catches runs that never started (schedule, permissions).
resource "google_monitoring_alert_policy" "no_recent_success" {
  display_name = "BMKG pipeline: no successful run for 3 hours"
  combiner     = "OR"
  enabled      = !var.scheduler_paused # a paused schedule is silent on purpose

  conditions {
    display_name = "No successful execution"
    condition_absent {
      filter   = "${local.run_count_filter} AND metric.labels.result = \"succeeded\""
      duration = "10800s"
      aggregations {
        alignment_period     = "300s"
        per_series_aligner   = "ALIGN_SUM"
        cross_series_reducer = "REDUCE_SUM"
        group_by_fields      = ["resource.label.job_name"]
      }
    }
  }

  documentation {
    content = "Check that the Cloud Scheduler job is enabled and its last attempt succeeded."
  }

  notification_channels = [google_monitoring_notification_channel.email.id]
}
