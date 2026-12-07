"""Trailer features: timed text overlays (callouts, title cards) and the per-project export mix.

Revision ID: e5b9c3d1a7f2
Revises: d7a2e4c9f610
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e5b9c3d1a7f2"
down_revision: Union[str, None] = "d7a2e4c9f610"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "text_overlays",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("start_ms", sa.Integer(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("position", sa.String(32), nullable=False, server_default="lower_third"),
        sa.Column("x", sa.Float(), nullable=True),
        sa.Column("y", sa.Float(), nullable=True),
        sa.Column("style", sa.JSON(), nullable=True),
        sa.Column("fade_in_ms", sa.Integer(), nullable=False, server_default="250"),
        sa.Column("fade_out_ms", sa.Integer(), nullable=False, server_default="250"),
        sa.Column("kind", sa.String(32), nullable=False, server_default="callout"),
        sa.Column("source", sa.String(32), nullable=False, server_default="manual"),
        sa.Column("enabled", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_text_overlays_project_id", "text_overlays", ["project_id"])
    op.create_table(
        "project_mix",
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("clip_audio_gain_db", sa.Float(), nullable=False, server_default="0"),
        sa.Column("clip_audio_muted", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("music_duck_db", sa.Float(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("project_mix")
    op.drop_index("ix_text_overlays_project_id", table_name="text_overlays")
    op.drop_table("text_overlays")
