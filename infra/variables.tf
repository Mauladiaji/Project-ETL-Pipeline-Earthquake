variable "project_id" {
  description = "GCP project that holds every resource of this pipeline."
  type        = string
}

variable "region" {
  description = "One region for all resources. us-central1 is inside the Cloud Storage free tier."
  type        = string
  default     = "us-central1"
}
