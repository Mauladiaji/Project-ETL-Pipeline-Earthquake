terraform {
  required_version = ">= 1.9"

  # State lives in a private, versioned bucket created once by hand (the bucket that holds the state
  # cannot be managed by that same state). Versioning keeps every earlier state; GCS also provides locking.
  backend "gcs" {
    bucket = "bmkg-pipeline-tfstate"
    prefix = "terraform/state"
  }

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 7.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}
