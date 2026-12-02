"""h3_default: measured frame range 124 to 345 (v1.5 B3-03, found by the Phase 2 GPU QA run on 2026-12-02).

The Diffusers MiniMax-H3 pipeline (MiniMaxH3PrepareLayoutStep) renders 5 to 15 seconds at 24 fps: num_frames,
rounded up to the 17n+5 series, must be between 120 and 360, i.e. 124 to 345. The validator enforces the range from
custom_frame_rule; frame_count_rule stays series_17n_plus_5.

Revision ID: f3a7d1e5b2c9
Revises: e8b2c6d4f9a1
Create Date: 2026-12-02 07:30:00.000000
"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f3a7d1e5b2c9"
down_revision: Union[str, None] = "e8b2c6d4f9a1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RANGE = {"min": 124, "max": 345, "source": "diffusers MiniMaxH3PrepareLayoutStep: 5 to 15 s at 24 fps"}
profiles = sa.table("workflow_profiles", sa.column("profile_key", sa.String), sa.column("custom_frame_rule", sa.JSON),
                    sa.column("notes", sa.Text))


def upgrade() -> None:
    op.execute(profiles.update().where(profiles.c.profile_key == "h3_default").values(
        custom_frame_rule=RANGE,
        notes=("Phase 0 measured 1024x576, 124 frames, 24 fps on the RTX 5090 (FL2VA 24.62 GB, Ref2VA 27.53 GB). "
               "Frames follow 17n+5 from 124 to 345 (5 to 15 s, enforced by the H3 pipeline). Other resolutions "
               "and longer clips are unverified for VRAM.")))


def downgrade() -> None:
    op.execute(profiles.update().where(profiles.c.profile_key == "h3_default").values(custom_frame_rule=None))
