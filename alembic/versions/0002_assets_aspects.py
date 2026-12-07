"""assets + aspects: metadados por conector saem das colunas e viram aspects tipados

Revision ID: 0002_assets_aspects
Revises: 0001_init
Create Date: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql as pg

revision = "0002_assets_aspects"
down_revision = "0001_init"
branch_labels = None
depends_on = None

# Tipos necessários para migrar os dados existentes. A definição completa
# (descrição + JSON Schema) é sincronizada pela aplicação a partir de kc.aspects.
SEED_TYPES = [
    ("drive.file", "drive", True),
    ("sheets.data", "sheets", False),
    ("kc.classification", "kc", False),
    ("kc.lineage", "kc", False),
    ("kc.freshness", "kc", False),
]


def upgrade() -> None:
    op.create_table(
        "aspect_types",
        sa.Column("slug", sa.String(100), primary_key=True),
        sa.Column("connector", sa.String(50), nullable=False),
        sa.Column("description", sa.Text, nullable=False, server_default=""),
        sa.Column("schema", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("embed", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("heavy", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_table(
        "asset_aspects",
        sa.Column("asset_id", sa.Integer, sa.ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("aspect_type", sa.String(100), sa.ForeignKey("aspect_types.slug"), primary_key=True),
        sa.Column("data", pg.JSONB, nullable=False, server_default="{}"),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_asset_aspects_aspect_type", "asset_aspects", ["aspect_type"])
    op.create_index(
        "ix_asset_aspects_data", "asset_aspects", ["data"], postgresql_using="gin", postgresql_ops={"data": "jsonb_path_ops"}
    )
    for slug, connector, _ in SEED_TYPES:
        op.execute(
            sa.text("INSERT INTO aspect_types (slug, connector) VALUES (:s, :c) ON CONFLICT DO NOTHING").bindparams(s=slug, c=connector)
        )

    # ---- dados: colunas -> aspects ------------------------------------------------
    op.execute(
        """
        INSERT INTO asset_aspects (asset_id, aspect_type, data)
        SELECT id, 'drive.file', jsonb_build_object(
            'mime_type', CASE kind WHEN 'sheet' THEN 'application/vnd.google-apps.spreadsheet'
                                   WHEN 'slides' THEN 'application/vnd.google-apps.presentation'
                                   WHEN 'doc' THEN 'application/vnd.google-apps.document'
                                   ELSE 'application/octet-stream' END,
            'owner_email', owner_email, 'parents', to_jsonb(parents), 'drive_id', drive_id,
            'modified_at', to_char(source_modified_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"+00:00"'),
            'web_view_link', uri)
        FROM assets
        """
    )
    op.execute(
        """
        INSERT INTO asset_aspects (asset_id, aspect_type, data)
        SELECT id, 'sheets.data', structured FROM assets WHERE structured IS NOT NULL
        """
    )
    op.execute(
        """
        INSERT INTO asset_aspects (asset_id, aspect_type, data)
        SELECT id, 'kc.classification',
               jsonb_strip_nulls(jsonb_build_object(
                 'method', coalesce(classification_method, 'none'),
                 'confidence', coalesce(classification_confidence, 0),
                 'candidates', metadata->'candidates',
                 'confirmed_by', metadata->>'confirmed_by'))
        FROM assets
        """
    )
    op.execute(
        """
        INSERT INTO asset_aspects (asset_id, aspect_type, data)
        SELECT a.id, 'kc.lineage',
               jsonb_build_object('references', coalesce(
                 (SELECT jsonb_agg(l.dst_external_id ORDER BY l.dst_external_id) FROM lineage_edges l WHERE l.src_asset_id = a.id),
                 '[]'::jsonb))
        FROM assets a
        """
    )
    op.execute(
        """
        INSERT INTO asset_aspects (asset_id, aspect_type, data)
        SELECT id, 'kc.freshness', jsonb_build_object(
            'source_modified_at', to_char(source_modified_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"+00:00"'),
            'indexed_at', to_char(coalesce(indexed_at, now()) AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"+00:00"'),
            'age_days', round((extract(epoch FROM now() - source_modified_at) / 86400)::numeric, 1),
            'stale', false)
        FROM assets
        """
    )
    # chunks passam a ser 'content' ou 'aspect'; os existentes são de conteúdo
    op.execute("UPDATE chunks SET meta = meta || '{\"part\": \"content\"}'::jsonb WHERE NOT meta ? 'part' OR meta->>'part' <> 'aspect'")

    op.alter_column("assets", "summary", new_column_name="description")
    for col in ("owner_email", "classification_method", "classification_confidence", "structured", "parents", "drive_id", "metadata", "source_modified_at"):
        op.drop_column("assets", col)
    op.drop_table("lineage_edges")


def downgrade() -> None:
    op.create_table(
        "lineage_edges",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("src_asset_id", sa.Integer, sa.ForeignKey("assets.id", ondelete="CASCADE"), nullable=False),
        sa.Column("dst_external_id", sa.String(300), nullable=False),
        sa.Column("relation", sa.String(40), nullable=False, server_default="references"),
        sa.UniqueConstraint("src_asset_id", "dst_external_id", "relation"),
    )
    op.alter_column("assets", "description", new_column_name="summary")
    op.add_column("assets", sa.Column("owner_email", sa.String(320)))
    op.add_column("assets", sa.Column("classification_method", sa.String(30)))
    op.add_column("assets", sa.Column("classification_confidence", sa.Float))
    op.add_column("assets", sa.Column("structured", pg.JSONB))
    op.add_column("assets", sa.Column("parents", pg.ARRAY(sa.Text), nullable=False, server_default="{}"))
    op.add_column("assets", sa.Column("drive_id", sa.String(200)))
    op.add_column("assets", sa.Column("metadata", pg.JSONB, nullable=False, server_default="{}"))
    op.add_column("assets", sa.Column("source_modified_at", sa.DateTime(timezone=True)))
    op.execute(
        """
        UPDATE assets a SET owner_email = x.data->>'owner_email', drive_id = x.data->>'drive_id',
               parents = ARRAY(SELECT jsonb_array_elements_text(coalesce(x.data->'parents', '[]'::jsonb))),
               source_modified_at = (x.data->>'modified_at')::timestamptz
        FROM asset_aspects x WHERE x.asset_id = a.id AND x.aspect_type = 'drive.file'
        """
    )
    op.execute("UPDATE assets a SET structured = x.data FROM asset_aspects x WHERE x.asset_id = a.id AND x.aspect_type = 'sheets.data'")
    op.execute(
        """
        UPDATE assets a SET classification_method = x.data->>'method',
               classification_confidence = (x.data->>'confidence')::float,
               metadata = jsonb_strip_nulls(jsonb_build_object('candidates', x.data->'candidates', 'confirmed_by', x.data->>'confirmed_by'))
        FROM asset_aspects x WHERE x.asset_id = a.id AND x.aspect_type = 'kc.classification'
        """
    )
    op.execute(
        """
        INSERT INTO lineage_edges (src_asset_id, dst_external_id)
        SELECT x.asset_id, r FROM asset_aspects x, jsonb_array_elements_text(x.data->'references') r
        WHERE x.aspect_type = 'kc.lineage'
        """
    )
    op.execute("DELETE FROM chunks WHERE meta->>'part' = 'aspect'")
    op.drop_table("asset_aspects")
    op.drop_table("aspect_types")
