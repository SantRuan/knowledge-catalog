terraform {
  required_version = ">= 1.6"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = ">= 3.5"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  gcp_apis = [
    "run.googleapis.com",
    "sqladmin.googleapis.com",
    "pubsub.googleapis.com",
    "cloudscheduler.googleapis.com",
    "secretmanager.googleapis.com",
    "drive.googleapis.com",
    "sheets.googleapis.com",
    "slides.googleapis.com",
    "docs.googleapis.com",
    "admin.googleapis.com",
    "aiplatform.googleapis.com",
  ]
  db_url = "postgresql+psycopg://${google_sql_user.app.name}:${random_password.db.result}@/kc?host=/cloudsql/${google_sql_database_instance.kc.connection_name}"
  common_env = {
    KC_GCP_PROJECT           = var.project_id
    KC_SOURCE_MODE           = "google"
    KC_AI_PROVIDER           = var.ai_provider
    KC_EMBED_PROVIDER        = var.embed_provider
    KC_GOOGLE_DWD_KEY_FILE   = "/secrets/dwd/key.json"
    KC_GOOGLE_ADMIN_SUBJECT  = var.workspace_admin_subject
    KC_GOOGLE_READER_SUBJECT = var.workspace_reader_subject
    KC_PUBSUB_VERIFY_OIDC    = "true"
    KC_PUBSUB_PUSH_AUDIENCE  = local.push_audience
  }
  # audiência fixa evita dependência circular (serviço <-> própria URL)
  push_audience = "kc-pubsub-push"
}

resource "google_project_service" "apis" {
  for_each           = toset(local.gcp_apis)
  service            = each.value
  disable_on_destroy = false
}

resource "random_password" "db" {
  length  = 32
  special = false
}
