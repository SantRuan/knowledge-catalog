variable "project_id" {
  type = string
}

variable "region" {
  type    = string
  default = "us-central1"
}

variable "image" {
  description = "Imagem do container (Artifact Registry), ex.: us-central1-docker.pkg.dev/proj/kc/kc:0.1.0"
  type        = string
}

variable "db_tier" {
  description = "POC: db-custom-1-3840. Produção (50+ times): db-custom-2-8192 com HA."
  type        = string
  default     = "db-custom-1-3840"
}

variable "db_high_availability" {
  type    = bool
  default = false
}

variable "ai_provider" {
  type    = string
  default = "vertex"
}

variable "embed_provider" {
  type    = string
  default = "vertex"
}

variable "workspace_admin_subject" {
  description = "Admin do Workspace impersonado (somente leitura do Directory)"
  type        = string
}

variable "workspace_reader_subject" {
  description = "Usuário técnico com acesso de leitura aos Shared Drives catalogados"
  type        = string
}

variable "slack_review_channel" {
  type    = string
  default = ""
}
