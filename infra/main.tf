# Foundation of the cloud deployment: APIs, raw zone, warehouse dataset, image registry and the
# identity the pipeline runs as. The Cloud Run job and its schedule are added once the image exists.

locals {
  apis = toset([
    "artifactregistry.googleapis.com",
    "bigquery.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "cloudscheduler.googleapis.com",
    "iam.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "run.googleapis.com",
    "storage.googleapis.com",
  ])
}

resource "google_project_service" "apis" {
  for_each           = local.apis
  service            = each.value
  disable_on_destroy = false # destroying the stack must not switch APIs off for the whole project
}

# --- Raw zone: the untouched BMKG responses, the source of truth for any rebuild ---
resource "google_storage_bucket" "raw" {
  name                        = "${var.project_id}-raw"
  location                    = var.region
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false # "terraform destroy" must not silently delete raw history

  depends_on = [google_project_service.apis]
}

# --- Warehouse ---
resource "google_bigquery_dataset" "bmkg" {
  dataset_id                 = "bmkg"
  location                   = var.region
  description                = "BMKG earthquake pipeline"
  delete_contents_on_destroy = false

  depends_on = [google_project_service.apis]
}

# --- Container images, keeping only the latest few to stay inside the free 0.5 GB ---
resource "google_artifact_registry_repository" "pipeline" {
  repository_id = "pipeline"
  location      = var.region
  format        = "DOCKER"

  cleanup_policies {
    id     = "keep-latest-three"
    action = "KEEP"
    most_recent_versions {
      keep_count = 3
    }
  }

  cleanup_policies {
    id     = "delete-older-than-a-day"
    action = "DELETE"
    condition {
      older_than = "86400s"
    }
  }

  depends_on = [google_project_service.apis]
}

# --- Identity of the pipeline: only what it needs, no key files ---
resource "google_service_account" "runtime" {
  account_id   = "pipeline-runtime"
  display_name = "Runs the BMKG pipeline"

  depends_on = [google_project_service.apis]
}

# Raw zone: may create and read objects, but not delete or overwrite them.
resource "google_storage_bucket_iam_member" "runtime_raw" {
  for_each = toset(["roles/storage.objectCreator", "roles/storage.objectViewer"])
  bucket   = google_storage_bucket.raw.name
  role     = each.value
  member   = google_service_account.runtime.member
}

# Warehouse: edit data in this dataset only; running query and load jobs is a project-level role.
resource "google_bigquery_dataset_iam_member" "runtime_data" {
  dataset_id = google_bigquery_dataset.bmkg.dataset_id
  role       = "roles/bigquery.dataEditor"
  member     = google_service_account.runtime.member
}

resource "google_project_iam_member" "runtime_jobs" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = google_service_account.runtime.member
}
