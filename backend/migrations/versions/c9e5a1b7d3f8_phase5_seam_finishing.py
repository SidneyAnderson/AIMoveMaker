"""Phase 5: seam finishing fields on video clips (PRD addendum v1.4 A10.2.1).

seam_grade, seam_transition, spatial_upscale (JSON), cadence_limit_enabled, seam_grade_required (bool, default
false; continuation clips set it true). Existing continuation clips are backfilled to seam_grade_required = true.

Revision ID: c9e5a1b7d3f8
Revises: b7d3f9a2c6e4
Create Date: 2026-12-02 14:00:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c9e5a1b7d3f8"
down_revision: Union[str, None] = "b7d3f9a2c6e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("video_clips") as b:
        b.add_column(sa.Column("seam_grade", sa.JSON(), nullable=True))
        b.add_column(sa.Column("seam_transition", sa.JSON(), nullable=True))
        b.add_column(sa.Column("cadence_limit_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("spatial_upscale", sa.JSON(), nullable=True))
        b.add_column(sa.Column("seam_grade_required", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.execute("UPDATE video_clips SET seam_grade_required = TRUE WHERE continuation_of_clip_id IS NOT NULL")


def downgrade() -> None:
    with op.batch_alter_table("video_clips") as b:
        for col in ("seam_grade_required", "spatial_upscale", "cadence_limit_enabled", "seam_transition",
                    "seam_grade"):
            b.drop_column(col)
