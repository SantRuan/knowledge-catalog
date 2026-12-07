# O Scheduler publica direto no Pub/Sub: nenhum endpoint extra é necessário.
resource "google_cloud_scheduler_job" "directory_sync" {
  name      = "kc-directory-sync"
  schedule  = "0 5 * * *" # diário: OUs, pessoas, gestores e grupos
  time_zone = "America/Sao_Paulo"
  pubsub_target {
    topic_name = google_pubsub_topic.changes.id
    data       = base64encode(jsonencode({ kind = "directory.sync", source = "drive" }))
  }
}

resource "google_cloud_scheduler_job" "reconcile" {
  name      = "kc-reconcile"
  schedule  = "30 * * * *" # de hora em hora: reclassifica, detecta ativos velhos/órfãos
  time_zone = "America/Sao_Paulo"
  pubsub_target {
    topic_name = google_pubsub_topic.changes.id
    data       = base64encode(jsonencode({ kind = "catalog.reconcile" }))
  }
}

resource "google_cloud_scheduler_job" "renew_channels" {
  name      = "kc-renew-drive-channels"
  schedule  = "0 */12 * * *"
  time_zone = "America/Sao_Paulo"
  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/projects/${var.project_id}/locations/${var.region}/jobs/${google_cloud_run_v2_job.jobs["renew-channels"].name}:run"
    oauth_token {
      service_account_email = google_service_account.runtime.email
    }
  }
}

resource "google_project_iam_member" "runtime_run_jobs" {
  project = var.project_id
  role    = "roles/run.invoker"
  member  = "serviceAccount:${google_service_account.runtime.email}"
}
