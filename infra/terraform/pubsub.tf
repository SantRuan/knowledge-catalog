resource "google_pubsub_topic" "changes" {
  name                       = "kc-change-events"
  message_retention_duration = "604800s"
}

resource "google_pubsub_topic" "updates" {
  name = "kc-catalog-updates"
}

resource "google_pubsub_topic" "dlq" {
  name = "kc-dead-letter"
}

resource "google_pubsub_subscription" "dlq_hold" {
  name                       = "kc-dead-letter-hold"
  topic                      = google_pubsub_topic.dlq.id
  message_retention_duration = "604800s"
}

resource "google_pubsub_subscription" "indexer" {
  name                 = "kc-indexer"
  topic                = google_pubsub_topic.changes.id
  ack_deadline_seconds = 300

  push_config {
    push_endpoint = "${google_cloud_run_v2_service.indexer.uri}/pubsub/push"
    oidc_token {
      service_account_email = google_service_account.pubsub_invoker.email
      audience              = local.push_audience
    }
  }
  retry_policy {
    minimum_backoff = "10s"
    maximum_backoff = "600s"
  }
  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.dlq.id
    max_delivery_attempts = 10
  }
}

resource "google_pubsub_subscription" "notifier" {
  name                 = "kc-notifier"
  topic                = google_pubsub_topic.updates.id
  ack_deadline_seconds = 60

  push_config {
    push_endpoint = "${google_cloud_run_v2_service.api.uri}/pubsub/notify"
    oidc_token {
      service_account_email = google_service_account.pubsub_invoker.email
      audience              = local.push_audience
    }
  }
  dead_letter_policy {
    dead_letter_topic     = google_pubsub_topic.dlq.id
    max_delivery_attempts = 5
  }
}
