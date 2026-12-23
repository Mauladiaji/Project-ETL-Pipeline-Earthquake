variable "project_id" {
  description = "GCP project that holds every resource of this pipeline."
  type        = string
}

variable "region" {
  description = "One region for all resources. us-central1 is inside the Cloud Storage free tier."
  type        = string
  default     = "us-central1"
}

variable "image_tag" {
  description = "Tag of the image in Artifact Registry that the job runs (the short git commit)."
  type        = string
}

variable "alert_email" {
  description = "Where alerts are sent. Set it in terraform.tfvars, which is not committed."
  type        = string
  sensitive   = true
}

variable "scheduler_paused" {
  description = "true = the hourly schedule exists but does not start the job."
  type        = bool
  default     = true
}
