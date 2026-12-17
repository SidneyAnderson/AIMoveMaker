"""Timeline editing: source in-points, shot volume and fades, audio trim column.

video_clips gains source_in_ms (where playback starts inside the rendered file, moved by a head trim or a split),
volume, fade_in_ms and fade_out_ms (the shot's own sound in the mix). audio_clips gains trim_in_ms, filled from
params.trim_in_ms where the trailer tools stored it. Idempotent: the data step only fills rows still at 0.

Revision ID: d2a7c4e9f1b3
Revises: c9e5a2b7d3f1
"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d2a7c4e9f1b3"
down_revision: Union[str, None] = "c9e5a2b7d3f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("video_clips", sa.Column("source_in_ms", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("video_clips", sa.Column("volume", sa.Float(), nullable=False, server_default="1.0"))
    op.add_column("video_clips", sa.Column("fade_in_ms", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("video_clips", sa.Column("fade_out_ms", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("audio_clips", sa.Column("trim_in_ms", sa.Integer(), nullable=False, server_default="0"))
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, params FROM audio_clips WHERE trim_in_ms = 0")).fetchall()
    for clip_id, params in rows:
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except ValueError:
                params = None
        trim = int((params or {}).get("trim_in_ms") or 0) if isinstance(params, dict) else 0
        if trim > 0:
            conn.execute(sa.text("UPDATE audio_clips SET trim_in_ms = :t WHERE id = :i"), {"t": trim, "i": clip_id})


def downgrade() -> None:
    with op.batch_alter_table("audio_clips") as batch:
        batch.drop_column("trim_in_ms")
    with op.batch_alter_table("video_clips") as batch:
        batch.drop_column("fade_out_ms")
        batch.drop_column("fade_in_ms")
        batch.drop_column("volume")
        batch.drop_column("source_in_ms")
