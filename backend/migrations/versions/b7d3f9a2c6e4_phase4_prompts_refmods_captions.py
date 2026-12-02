"""Phase 4: structured prompts, RefMods and captions (Phase 4 Note v1.0 N1, N2, N5; BUILD_GUIDE Phase 4).

keyframes / video_clips: structured_prompt_json, structured_prompt_draft_json, refmods_json.
tracks.type gains `caption`; model roles gain asr, aligner, tts, segmenter; job types gain transcription and
segmentation. New table caption_cues.

Revision ID: b7d3f9a2c6e4
Revises: a4c8e2f6b1d3
Create Date: 2026-12-02 12:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b7d3f9a2c6e4"
down_revision: Union[str, None] = "a4c8e2f6b1d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TYPE track_type_enum ADD VALUE IF NOT EXISTS 'caption'")
        for value in ("asr", "aligner", "tts", "segmenter"):
            op.execute(f"ALTER TYPE model_role_enum ADD VALUE IF NOT EXISTS '{value}'")
        for value in ("transcription", "segmentation"):
            op.execute(f"ALTER TYPE job_type_enum ADD VALUE IF NOT EXISTS '{value}'")
    for table in ("keyframes", "video_clips"):
        with op.batch_alter_table(table) as b:
            b.add_column(sa.Column("structured_prompt_json", sa.JSON(), nullable=True))
            b.add_column(sa.Column("structured_prompt_draft_json", sa.JSON(), nullable=True))
            b.add_column(sa.Column("refmods_json", sa.JSON(), nullable=True))
    op.create_table(
        "caption_cues",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("track_id", sa.String(36), sa.ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("start_ms", sa.Integer(), nullable=False),
        sa.Column("end_ms", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("words_json", sa.JSON(), nullable=True),
        sa.Column("language", sa.String(16), nullable=True),
        sa.Column("source_asset_id", sa.String(36), sa.ForeignKey("assets.id"), nullable=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("jobs.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_caption_cues_track_start", "caption_cues", ["track_id", "start_ms"])


def downgrade() -> None:
    op.drop_index("ix_caption_cues_track_start", table_name="caption_cues")
    op.drop_table("caption_cues")
    for table in ("video_clips", "keyframes"):
        with op.batch_alter_table(table) as b:
            b.drop_column("refmods_json")
            b.drop_column("structured_prompt_draft_json")
            b.drop_column("structured_prompt_json")
    # PostgreSQL cannot drop the `caption` enum value; it stays unused after a downgrade.
