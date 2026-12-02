"""Phase 3: Seed Hunter previews, Stage 2 and continuation lineage (PRD addendum v1.4 A9.5, A8.4; v1.5 B4).

video_clips (A9.5): preview_seed_base, preview_asset_ids, promoted_preview_index, stage2_seed, stage1_cache_key,
continuation_of_clip_id, overlap_frames, extension_index, drift_ack, stale.
audio_clips (BUILD_GUIDE Phase 3): dialogue_cloned (voice reference of a Ref2VA shot), forced_latent (TBD, stored).
assets (A8.4): subtype gains preview, dialogue, continuation, upscaled, first_frame, last_frame.

Revision ID: a4c8e2f6b1d3
Revises: f3a7d1e5b2c9
Create Date: 2026-12-02 10:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a4c8e2f6b1d3"
down_revision: Union[str, None] = "f3a7d1e5b2c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW_SUBTYPES = ("preview", "dialogue", "continuation", "upscaled", "first_frame", "last_frame")


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for value in NEW_SUBTYPES:
            op.execute(f"ALTER TYPE asset_subtype_enum ADD VALUE IF NOT EXISTS '{value}'")
    with op.batch_alter_table("video_clips") as b:
        b.add_column(sa.Column("preview_seed_base", sa.Integer(), nullable=True))
        b.add_column(sa.Column("preview_asset_ids", sa.JSON(), nullable=True))
        b.add_column(sa.Column("promoted_preview_index", sa.Integer(), nullable=True))
        b.add_column(sa.Column("stage2_seed", sa.Integer(), nullable=True))
        b.add_column(sa.Column("stage1_cache_key", sa.String(255), nullable=True))
        b.add_column(sa.Column("continuation_of_clip_id", sa.String(36), nullable=True))
        b.add_column(sa.Column("overlap_frames", sa.Integer(), nullable=True))
        b.add_column(sa.Column("extension_index", sa.Integer(), nullable=False, server_default="0"))
        b.add_column(sa.Column("drift_ack", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("stale", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.create_foreign_key("fk_video_clips_continuation_of", "video_clips", ["continuation_of_clip_id"], ["id"])
    with op.batch_alter_table("audio_clips") as b:
        b.add_column(sa.Column("dialogue_cloned", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("forced_latent", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    # PostgreSQL cannot drop enum values; the added subtypes stay (unused) after a downgrade.
    with op.batch_alter_table("audio_clips") as b:
        b.drop_column("forced_latent")
        b.drop_column("dialogue_cloned")
    with op.batch_alter_table("video_clips") as b:
        b.drop_constraint("fk_video_clips_continuation_of", type_="foreignkey")
        for col in ("stale", "drift_ack", "extension_index", "overlap_frames", "continuation_of_clip_id",
                    "stage1_cache_key", "stage2_seed", "promoted_preview_index", "preview_asset_ids",
                    "preview_seed_base"):
            b.drop_column(col)
