"""Project save/load, asset library lineage and incremental re-render (owner request, December 7, 2026).

assets: version, parent_asset_id, lineage (job, inputs, model, seed, prompt), thumbnail_path, label, origin,
entity_type/entity_id (the keyframe, shot or audio clip it is a version of) and input_hash.
video_clips: rendered_input_hash and rendered_inputs, the shot inputs its current output was rendered from, so the
app can tell which shots are stale and re-render only those.

Revision ID: f6c2a8d4e1b7
Revises: d7a2e4c9f610
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f6c2a8d4e1b7"
down_revision: Union[str, None] = "d7a2e4c9f610"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ASSET_COLUMNS = (
    ("version", lambda: sa.Column("version", sa.Integer(), nullable=False, server_default="1")),
    ("parent_asset_id", lambda: sa.Column("parent_asset_id", sa.String(36), nullable=True)),
    ("lineage", lambda: sa.Column("lineage", sa.JSON(), nullable=True)),
    ("thumbnail_path", lambda: sa.Column("thumbnail_path", sa.Text(), nullable=True)),
    ("label", lambda: sa.Column("label", sa.String(255), nullable=True)),
    ("origin", lambda: sa.Column("origin", sa.String(20), nullable=False, server_default="generated")),
    ("entity_type", lambda: sa.Column("entity_type", sa.String(20), nullable=True)),
    ("entity_id", lambda: sa.Column("entity_id", sa.String(36), nullable=True)),
    ("input_hash", lambda: sa.Column("input_hash", sa.String(64), nullable=True)),
)
_CLIP_COLUMNS = (
    ("rendered_input_hash", lambda: sa.Column("rendered_input_hash", sa.String(64), nullable=True)),
    ("rendered_inputs", lambda: sa.Column("rendered_inputs", sa.JSON(), nullable=True)),
)


def upgrade() -> None:
    for _, col in _ASSET_COLUMNS:
        op.add_column("assets", col())
    for _, col in _CLIP_COLUMNS:
        op.add_column("video_clips", col())
    op.create_index("ix_assets_entity", "assets", ["entity_type", "entity_id"])
    op.create_index("ix_assets_parent", "assets", ["parent_asset_id"])


def downgrade() -> None:
    op.drop_index("ix_assets_parent", table_name="assets")
    op.drop_index("ix_assets_entity", table_name="assets")
    with op.batch_alter_table("video_clips") as batch:
        for name, _ in _CLIP_COLUMNS:
            batch.drop_column(name)
    with op.batch_alter_table("assets") as batch:
        for name, _ in _ASSET_COLUMNS:
            batch.drop_column(name)
