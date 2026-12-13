output "raw_bucket" {
  value = google_storage_bucket.raw.name
}

output "dataset" {
  value = google_bigquery_dataset.bmkg.dataset_id
}

output "image_repository" {
  description = "Prefix for docker tag and push."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.pipeline.repository_id}"
}

output "runtime_service_account" {
  value = google_service_account.runtime.email
}
