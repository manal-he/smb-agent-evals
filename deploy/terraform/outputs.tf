output "service_url" {
  value = google_cloud_run_v2_service.agent.uri
}

output "service_account" {
  value = google_service_account.agent.email
}
