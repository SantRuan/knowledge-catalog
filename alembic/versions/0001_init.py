"""schema inicial do catálogo

Revision ID: 0001_init
Revises:
Create Date: 2026-12-06
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql as pg

revision = "0001_init"
down_revision = None
branch_labels = None
depends_on = None

EMBED_DIM = 768  # igual a kc.models.EMBED_DIM


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS unaccent")
    # unaccent() não é IMMUTABLE; o wrapper permite usá-lo numa coluna gerada.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION unaccent_imm(text) RETURNS text
        LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
        AS $$ SELECT public.unaccent('public.unaccent'::regdictionary, $1) $$
        """
    )

    op.create_table(
        "domains",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("slug", sa.String(80), nullable=False, unique=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("keywords", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
        sa.Column("centroid", Vector(EMBED_DIM), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_table(
        "teams",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("slug", sa.String(80), nullable=False, unique=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("org_unit_path", sa.String(400), unique=True),
        sa.Column("parent_team_id", sa.Integer, sa.ForeignKey("teams.id", ondelete="SET NULL")),
        sa.Column("domain_id", sa.Integer, sa.ForeignKey("domains.id", ondelete="SET NULL")),
        sa.Column("slack_channel", sa.String(80)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_table(
        "team_sources",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("team_id", sa.Integer, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("ref", sa.String(300), nullable=False),
        sa.UniqueConstraint("kind", "ref"),
    )
    op.create_table(
        "people",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("email", sa.String(320), nullable=False, unique=True),
        sa.Column("name", sa.String(200), nullable=False, server_default=""),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("team_id", sa.Integer, sa.ForeignKey("teams.id", ondelete="SET NULL")),
        sa.Column("manager_email", sa.String(320)),
        sa.Column("groups", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
        sa.Column("slack_user_id", sa.String(40)),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "assets",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("source", sa.String(30), nullable=False),
        sa.Column("external_id", sa.String(300), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("title", sa.Text, nullable=False),
        sa.Column("uri", sa.Text, nullable=False, server_default=""),
        sa.Column("owner_email", sa.String(320)),
        sa.Column("team_id", sa.Integer, sa.ForeignKey("teams.id", ondelete="SET NULL")),
        sa.Column("domain_id", sa.Integer, sa.ForeignKey("domains.id", ondelete="SET NULL")),
        sa.Column("classification_method", sa.String(30)),
        sa.Column("classification_confidence", sa.Float),
        sa.Column("status", sa.String(30), nullable=False, server_default="active"),
        sa.Column("content_sha256", sa.String(64)),
        sa.Column("structured", pg.JSONB),
        sa.Column("summary", sa.Text, nullable=False, server_default=""),
        sa.Column("parents", pg.ARRAY(sa.Text), nullable=False, server_default="{}"),
        sa.Column("drive_id", sa.String(200)),
        sa.Column("metadata", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("source_modified_at", sa.DateTime(timezone=True)),
        sa.Column("indexed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("source", "external_id"),
    )
    op.create_index("ix_assets_domain_status", "assets", ["domain_id", "status"])
    op.create_table(
        "asset_versions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("asset_id", sa.Integer, sa.ForeignKey("assets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("source_modified_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_asset_versions_asset_id", "asset_versions", ["asset_id"])
    op.create_table(
        "chunks",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("asset_id", sa.Integer, sa.ForeignKey("assets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ord", sa.Integer, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("embedding", Vector(EMBED_DIM), nullable=False),
        sa.Column(
            "tsv",
            pg.TSVECTOR,
            sa.Computed("to_tsvector('simple', unaccent_imm(text))", persisted=True),
        ),
        sa.Column("meta", pg.JSONB, nullable=False, server_default="{}"),
    )
    op.create_index("ix_chunks_asset_id", "chunks", ["asset_id"])
    op.execute(
        "CREATE INDEX ix_chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops)"
    )
    op.create_index("ix_chunks_tsv", "chunks", ["tsv"], postgresql_using="gin")
    op.create_table(
        "asset_acl",
        sa.Column("asset_id", sa.Integer, sa.ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("principal", sa.String(400), primary_key=True),
        sa.Column("role", sa.String(30), nullable=False, server_default="reader"),
    )
    op.create_index("ix_asset_acl_principal", "asset_acl", ["principal"])
    op.create_table(
        "lineage_edges",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("src_asset_id", sa.Integer, sa.ForeignKey("assets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("dst_external_id", sa.String(300), nullable=False),
        sa.Column("relation", sa.String(40), nullable=False, server_default="references"),
        sa.UniqueConstraint("src_asset_id", "dst_external_id", "relation"),
    )
    op.create_table(
        "glossary_terms",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("domain_id", sa.Integer, sa.ForeignKey("domains.id", ondelete="CASCADE"), nullable=False),
        sa.Column("term", sa.String(200), nullable=False),
        sa.Column("definition", sa.Text, nullable=False, server_default=""),
        sa.UniqueConstraint("domain_id", "term"),
    )
    op.create_table(
        "sync_state",
        sa.Column("key", sa.String(300), primary_key=True),
        sa.Column("value", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_table(
        "events_log",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("event_id", sa.String(200), nullable=False, unique=True),
        sa.Column("kind", sa.String(60), nullable=False),
        sa.Column("payload", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("detail", sa.Text, nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )


def downgrade() -> None:
    for t in (
        "events_log",
        "sync_state",
        "glossary_terms",
        "lineage_edges",
        "asset_acl",
        "chunks",
        "asset_versions",
        "assets",
        "people",
        "team_sources",
        "teams",
        "domains",
    ):
        op.drop_table(t)
    op.execute("DROP FUNCTION IF EXISTS unaccent_imm(text)")
