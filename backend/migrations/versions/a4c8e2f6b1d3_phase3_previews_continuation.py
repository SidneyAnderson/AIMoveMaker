"""Phase 3: clip previews (Seed Hunter), continuation and voice clone fields (BUILD_GUIDE Phase 3; v1.5 B4).

video_clips: preview_seeds_json (list of {seed, asset_id, peak_reserved_gb}), selected_preview (index into it),
overlap_frames (frames of the source a continuation conditioned on), drift_counter (continuations since the last
fresh shot). audio_clips: dialogue_cloned (used as the voice reference of a Ref2VA shot), forced_latent (TBD,
v1.4 force_audio latent lock; stored only).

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


def upgrade() -> None:
    with op.batch_alter_table("video_clips") as b:
        b.add_column(sa.Column("preview_seeds_json", sa.JSON(), nullable=True))
        b.add_column(sa.Column("selected_preview", sa.Integer(), nullable=True))
        b.add_column(sa.Column("overlap_frames", sa.Integer(), nullable=True))
        b.add_column(sa.Column("drift_counter", sa.Integer(), nullable=False, server_default="0"))
    with op.batch_alter_table("audio_clips") as b:
        b.add_column(sa.Column("dialogue_cloned", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("forced_latent", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    with op.batch_alter_table("audio_clips") as b:
        b.drop_column("forced_latent")
        b.drop_column("dialogue_cloned")
    with op.batch_alter_table("video_clips") as b:
        b.drop_column("drift_counter")
        b.drop_column("overlap_frames")
        b.drop_column("selected_preview")
        b.drop_column("preview_seeds_json")
