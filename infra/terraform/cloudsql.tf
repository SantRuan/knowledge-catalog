resource "google_sql_database_instance" "kc" {
  name             = "kc-postgres"
  database_version = "POSTGRES_16"
  region           = var.region

  settings {
    tier              = var.db_tier
    availability_type = var.db_high_availability ? "REGIONAL" : "ZONAL"
    disk_autoresize   = true
    disk_size         = 20

    backup_configuration {
      enabled                        = true
      point_in_time_recovery_enabled = true
    }
    ip_configuration {
      ipv4_enabled = true # acesso apenas via Cloud SQL connector (IAM); sem redes autorizadas
      ssl_mode     = "ENCRYPTED_ONLY"
    }
    database_flags {
      name  = "cloudsql.iam_authentication"
      value = "on"
    }
    insights_config {
      query_insights_enabled = true
    }
  }
  deletion_protection = true
  depends_on          = [google_project_service.apis]
}

resource "google_sql_database" "kc" {
  name     = "kc"
  instance = google_sql_database_instance.kc.name
}

resource "google_sql_user" "app" {
  name     = "kc_app"
  instance = google_sql_database_instance.kc.name
  password = random_password.db.result
}
