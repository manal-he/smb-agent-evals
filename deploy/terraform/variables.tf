variable "project_id" {
  description = "GCP project id"
  type        = string
  default     = "YOUR_PROJECT_ID"
}

variable "region" {
  description = "Region for Cloud Run and Artifact Registry"
  type        = string
  default     = "europe-west1"
}

variable "image" {
  description = "Container image; defaults to the Artifact Registry repo created here"
  type        = string
  default     = ""
}
