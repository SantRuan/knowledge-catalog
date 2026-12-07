locals {
  secret_env = {
    KC_DATABASE_URL         = "kc-database-url"
    KC_SLACK_BOT_TOKEN      = "kc-slack-bot-token"
    KC_SLACK_SIGNING_SECRET = "kc-slack-signing-secret"
    KC_DRIVE_WEBHOOK_TOKEN  = "kc-drive-webhook-token"
    ANTHROPIC_API_KEY       = "kc-anthropic-api-key"
  }
  services = {
    api = {
      max_instances = 10
      timeout       = "60s"
      env           = { KC_SLACK_REVIEW_CHANNEL = var.slack_review_channel }
    }
    indexer = {
      max_instances = 5
      timeout       = "600s"
      env           = {}
    }
  }
}

resource "google_cloud_run_v2_service" "api" {
  name     = "kc-api"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_ALL" # Slack e Drive precisam alcançar; endpoints validam assinatura/token

  template {
    service_account = google_service_account.runtime.email
    timeout         = local.services.api.timeout
    scaling {
      min_instance_count = 0
      max_instance_count = local.services.api.max_instances
    }
    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.kc.connection_name]
      }
    }
    volumes {
      name = "dwd"
      secret {
        secret = google_secret_manager_secret.s["kc-dwd-key"].secret_id
        items {
          version = "latest"
          path    = "key.json"
        }
      }
    }
    containers {
      image = var.image
      resources {
        limits   = { cpu = "1", memory = "1Gi" }
        cpu_idle = true
      }
      dynamic "env" {
        for_each = merge(local.common_env, local.services.api.env)
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.secret_env
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = env.value
              version = "latest"
            }
          }
        }
      }
      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }
      volume_mounts {
        name       = "dwd"
        mount_path = "/secrets/dwd"
      }
    }
  }
  depends_on = [google_secret_manager_secret_version.db_url]
}

resource "google_cloud_run_v2_service" "indexer" {
  name     = "kc-indexer"
  location = var.region
  ingress  = "INGRESS_TRAFFIC_INTERNAL_ONLY" # só Pub/Sub push (OIDC)

  template {
    service_account                  = google_service_account.runtime.email
    timeout                          = local.services.indexer.timeout
    max_instance_request_concurrency = 4
    scaling {
      min_instance_count = 0
      max_instance_count = local.services.indexer.max_instances
    }
    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.kc.connection_name]
      }
    }
    volumes {
      name = "dwd"
      secret {
        secret = google_secret_manager_secret.s["kc-dwd-key"].secret_id
        items {
          version = "latest"
          path    = "key.json"
        }
      }
    }
    containers {
      image = var.image
      resources {
        limits   = { cpu = "1", memory = "2Gi" }
        cpu_idle = true
      }
      dynamic "env" {
        for_each = local.common_env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.secret_env
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = env.value
              version = "latest"
            }
          }
        }
      }
      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }
      volume_mounts {
        name       = "dwd"
        mount_path = "/secrets/dwd"
      }
    }
  }
  depends_on = [google_secret_manager_secret_version.db_url]
}

# Job de migrations (alembic upgrade head) e de renovação dos canais do Drive
resource "google_cloud_run_v2_job" "jobs" {
  for_each = {
    migrate        = ["alembic", "upgrade", "head"]
    renew-channels = ["python", "scripts/renew_watch_channels.py"]
  }
  name     = "kc-${each.key}"
  location = var.region

  template {
    template {
      service_account = google_service_account.runtime.email
      volumes {
        name = "cloudsql"
        cloud_sql_instance {
          instances = [google_sql_database_instance.kc.connection_name]
        }
      }
      volumes {
        name = "dwd"
        secret {
          secret = google_secret_manager_secret.s["kc-dwd-key"].secret_id
          items {
            version = "latest"
            path    = "key.json"
          }
        }
      }
      containers {
        image   = var.image
        command = each.value
        dynamic "env" {
          for_each = local.common_env
          content {
            name  = env.key
            value = env.value
          }
        }
        dynamic "env" {
          for_each = { KC_DATABASE_URL = "kc-database-url", KC_DRIVE_WEBHOOK_TOKEN = "kc-drive-webhook-token" }
          content {
            name = env.key
            value_source {
              secret_key_ref {
                secret  = env.value
                version = "latest"
              }
            }
          }
        }
        env {
          name  = "KC_DRIVE_WEBHOOK_URL"
          value = "${google_cloud_run_v2_service.api.uri}/webhooks/drive"
        }
        volume_mounts {
          name       = "cloudsql"
          mount_path = "/cloudsql"
        }
        volume_mounts {
          name       = "dwd"
          mount_path = "/secrets/dwd"
        }
      }
    }
  }
  depends_on = [google_secret_manager_secret_version.db_url]
}
