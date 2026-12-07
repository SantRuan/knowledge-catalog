# Os valores são adicionados fora do Terraform (gcloud secrets versions add ...),
# para que segredos nunca fiquem no state.
resource "google_secret_manager_secret" "s" {
  for_each  = toset(["kc-dwd-key", "kc-slack-bot-token", "kc-slack-signing-secret", "kc-drive-webhook-token", "kc-anthropic-api-key"])
  secret_id = each.value
  replication {
    auto {}
  }
}

resource "google_secret_manager_secret" "db_url" {
  secret_id = "kc-database-url"
  replication {
    auto {}
  }
}

resource "google_secret_manager_secret_version" "db_url" {
  secret      = google_secret_manager_secret.db_url.id
  secret_data = local.db_url
}

resource "google_secret_manager_secret_iam_member" "runtime_access" {
  for_each  = merge({ for k, v in google_secret_manager_secret.s : k => v.id }, { "kc-database-url" = google_secret_manager_secret.db_url.id })
  secret_id = each.value
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime.email}"
}
