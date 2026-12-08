"""LoRA content rating and preview image.

lora_registry gains content_rating (PG, PG-13, R, X, XXX), rating_source (default, civitai, user), civitai_version_id,
preview_path, preview_source and preview_media_type. Rows already flagged nsfw_flag become rated R with source "user"
(someone set that flag by hand). civitai_version_id is filled from the import that created the LoRA. Idempotent:
running the data steps again changes nothing.

Revision ID: c9e5a2b7d3f1
Revises: b8d4f1a6c2e9
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c9e5a2b7d3f1"
down_revision: Union[str, None] = "b8d4f1a6c2e9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("lora_registry", sa.Column("content_rating", sa.String(8), nullable=False, server_default="PG"))
    op.add_column("lora_registry", sa.Column("rating_source", sa.String(16), nullable=False, server_default="default"))
    op.add_column("lora_registry", sa.Column("civitai_version_id", sa.String(100), nullable=True))
    op.add_column("lora_registry", sa.Column("preview_path", sa.Text(), nullable=True))
    op.add_column("lora_registry", sa.Column("preview_source", sa.String(16), nullable=True))
    op.add_column("lora_registry", sa.Column("preview_media_type", sa.String(40), nullable=True))
    conn = op.get_bind()
    conn.execute(sa.text(
        "UPDATE lora_registry SET content_rating = 'R', rating_source = 'user' WHERE nsfw_flag = :t"
    ).bindparams(t=True))
    conn.execute(sa.text(
        "UPDATE lora_registry SET civitai_version_id = ("
        " SELECT m.civitai_version_id FROM model_imports m WHERE m.lora_id = lora_registry.id"
        " AND m.civitai_version_id IS NOT NULL ORDER BY m.created_at DESC LIMIT 1)"
        " WHERE civitai_version_id IS NULL"
    ))


def downgrade() -> None:
    with op.batch_alter_table("lora_registry") as batch:
        batch.drop_column("preview_media_type")
        batch.drop_column("preview_source")
        batch.drop_column("preview_path")
        batch.drop_column("civitai_version_id")
        batch.drop_column("rating_source")
        batch.drop_column("content_rating")
