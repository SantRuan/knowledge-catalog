from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Toda a configuração vem de variáveis de ambiente (prefixo KC_)."""

    model_config = SettingsConfigDict(env_prefix="KC_", env_file=".env", extra="ignore")

    # Banco
    database_url: str = "postgresql+psycopg://kc:kc@localhost:5432/kc"

    # Mensageria
    bus: str = "pubsub"  # pubsub | memory
    gcp_project: str = "kc-local"
    topic_changes: str = "kc-change-events"
    topic_updates: str = "kc-catalog-updates"
    sub_indexer: str = "kc-indexer"
    sub_notifier: str = "kc-notifier"
    pubsub_verify_oidc: bool = False
    pubsub_push_audience: str = ""

    # Fonte de dados: fixtures (POC offline) ou google (APIs reais)
    source_mode: str = "fixtures"  # fixtures | google
    fixtures_dir: str = "fixtures"
    google_dwd_key_file: str = ""  # chave da SA com domain-wide delegation
    google_admin_subject: str = ""  # admin do Workspace impersonado (Directory)
    google_reader_subject: str = ""  # usuário técnico que lê o Drive
    google_customer: str = "my_customer"
    drive_webhook_url: str = ""
    drive_webhook_token: str = ""

    # IA
    ai_provider: str = "mock"  # LLM: mock | vertex | anthropic
    embed_provider: str = "mock"  # embeddings: mock | vertex
    embed_dim: int = 768
    vertex_location: str = "us-central1"
    vertex_embed_model: str = "text-embedding-005"
    vertex_llm_model: str = "gemini-2.5-flash"
    anthropic_model: str = "claude-sonnet-5-5"

    # Classificação de domínio
    classify_min_confidence: float = 0.55
    router_multi_domain_margin: float = 0.08

    # Slack
    slack_bot_token: str = ""
    slack_signing_secret: str = ""
    slack_review_channel: str = ""

    # Freshness: ativo sem atualização há N dias gera alerta
    stale_after_days: int = 90


@lru_cache
def get_settings() -> Settings:
    return Settings()
