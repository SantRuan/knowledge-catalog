output "api_url" {
  value = google_cloud_run_v2_service.api.uri
}

output "slack_request_url" {
  value = "${google_cloud_run_v2_service.api.uri}/slack/events"
}

output "drive_webhook_url" {
  value = "${google_cloud_run_v2_service.api.uri}/webhooks/drive"
}

output "workspace_reader_sa_client_id" {
  description = "Autorize este Client ID com os escopos somente-leitura no Admin Console (domain-wide delegation)"
  value       = google_service_account.workspace_reader.unique_id
}

output "cloudsql_connection_name" {
  value = google_sql_database_instance.kc.connection_name
}
