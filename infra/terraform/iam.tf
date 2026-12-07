data "google_project" "this" {}

# SA do runtime (api + indexer + jobs). A chave com domain-wide delegation é de
# outra SA (kc-workspace-reader) e fica no Secret Manager; o admin do Workspace
# autoriza os escopos somente-leitura no Admin Console.
resource "google_service_account" "runtime" {
  account_id   = "kc-runtime"
  display_name = "Knowledge Catalog runtime"
}

resource "google_service_account" "workspace_reader" {
  account_id   = "kc-workspace-reader"
  display_name = "Knowledge Catalog - leitura do Workspace (DWD)"
}

resource "google_service_account" "pubsub_invoker" {
  account_id   = "kc-pubsub-invoker"
  display_name = "Pub/Sub push -> Cloud Run"
}

resource "google_project_iam_member" "runtime_roles" {
  for_each = toset([
    "roles/cloudsql.client",
    "roles/pubsub.publisher",
    "roles/aiplatform.user",
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.runtime.email}"
}

resource "google_cloud_run_v2_service_iam_member" "indexer_invoker" {
  name     = google_cloud_run_v2_service.indexer.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.pubsub_invoker.email}"
}

resource "google_cloud_run_v2_service_iam_member" "api_pubsub_invoker" {
  name     = google_cloud_run_v2_service.api.name
  location = var.region
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.pubsub_invoker.email}"
}

# Pub/Sub precisa publicar na DLQ e confirmar a assinatura de origem
locals {
  pubsub_agent = "serviceAccount:service-${data.google_project.this.number}@gcp-sa-pubsub.iam.gserviceaccount.com"
}

resource "google_pubsub_topic_iam_member" "dlq_publisher" {
  topic  = google_pubsub_topic.dlq.id
  role   = "roles/pubsub.publisher"
  member = local.pubsub_agent
}

resource "google_pubsub_subscription_iam_member" "dlq_subscriber" {
  for_each     = { indexer = google_pubsub_subscription.indexer.id, notifier = google_pubsub_subscription.notifier.id }
  subscription = each.value
  role         = "roles/pubsub.subscriber"
  member       = local.pubsub_agent
}

resource "google_service_account_iam_member" "pubsub_token_creator" {
  service_account_id = google_service_account.pubsub_invoker.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = local.pubsub_agent
}
