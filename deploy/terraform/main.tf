# Minimal footprint for the agent on Cloud Run. Secret *values* are never managed here.

locals {
  image = var.image != "" ? var.image : "${var.region}-docker.pkg.dev/${var.project_id}/smb-agent/smb-agent:latest"
}

resource "google_project_service" "apis" {
  for_each           = toset(["run.googleapis.com", "artifactregistry.googleapis.com", "secretmanager.googleapis.com", "aiplatform.googleapis.com"])
  service            = each.value
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "repo" {
  repository_id = "smb-agent"
  location      = var.region
  format        = "DOCKER"
  depends_on    = [google_project_service.apis]
}

resource "google_service_account" "agent" {
  account_id   = "smb-agent"
  display_name = "smb-agent runtime"
}

# Least privilege: call Vertex AI models, read the two secrets. Nothing else.
resource "google_project_iam_member" "vertex_user" {
  project = var.project_id
  role    = "roles/aiplatform.user"
  member  = "serviceAccount:${google_service_account.agent.email}"
}

resource "google_secret_manager_secret" "secrets" {
  for_each  = toset(["smb-webhook-secret", "smb-api-token"])
  secret_id = each.value
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "access" {
  for_each  = google_secret_manager_secret.secrets
  secret_id = each.value.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent.email}"
}

resource "google_cloud_run_v2_service" "agent" {
  name     = "smb-agent"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL"

  template {
    service_account = google_service_account.agent.email
    scaling {
      min_instance_count = 0
      max_instance_count = 1 # in-memory run state; see README "Limitations"
    }
    containers {
      image = local.image
      env {
        name  = "SMB_ENV"
        value = "prod"
      }
      env {
        name  = "SMB_LLM_PROVIDER"
        value = "vertex"
      }
      env {
        name  = "SMB_GCP_PROJECT"
        value = var.project_id
      }
      env {
        name  = "SMB_NOW"
        value = "now"
      }
      env {
        name  = "SMB_DATA_DIR"
        value = "/tmp/smb-data"
      }
      env {
        name = "SMB_WEBHOOK_SECRET"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.secrets["smb-webhook-secret"].secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "SMB_API_TOKEN"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.secrets["smb-api-token"].secret_id
            version = "latest"
          }
        }
      }
    }
  }
  depends_on = [google_secret_manager_secret_iam_member.access]
}
