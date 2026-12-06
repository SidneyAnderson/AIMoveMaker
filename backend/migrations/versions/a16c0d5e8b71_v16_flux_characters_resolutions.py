"""v1.6: resolution whitelist, 1024x576 migration, characters (C2, C6, C13).

Existing 1024x576 projects become 1344x768. Clips and stills rendered at 1024x576 or the withdrawn
768x448 preview size are flagged needs_rerender. Their files are not rewritten, cropped, or upscaled.

Revision ID: a16c0d5e8b71
Revises: d2a6c4e8f1b5
Create Date: 2026-12-06 20:30:00.000000
"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a16c0d5e8b71"
down_revision: Union[str, None] = "d2a6c4e8f1b5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_H3_RESOLUTIONS = [
    {"width": 1024, "height": 576, "megapixels": 0.59, "label": "1024x576 (16:9)", "stage": "native",
     "is_verified": True},
]
OLD_NOTES = ("Phase 0 measured 1024x576, 124 frames, 24 fps on the RTX 5090 (FL2VA 24.62 GB, Ref2VA 27.53 GB). "
             "Frames follow 17n+5 from 124 to 345 (5 to 15 s, enforced by the H3 pipeline). Other resolutions "
             "and longer clips are unverified for VRAM.")


def _h3_resolutions() -> list[dict]:
    from backend.resolutions import h3_legal_resolutions

    return h3_legal_resolutions()


def upgrade() -> None:
    with op.batch_alter_table("model_registry") as b:
        b.add_column(sa.Column("allowed_resolutions", sa.JSON(), nullable=True))
    with op.batch_alter_table("assets") as b:
        b.add_column(sa.Column("needs_rerender", sa.Boolean(), nullable=False, server_default=sa.false()))
    with op.batch_alter_table("video_clips") as b:
        b.add_column(sa.Column("needs_rerender", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("character_ids", sa.JSON(), nullable=True))
    with op.batch_alter_table("keyframes") as b:
        b.add_column(sa.Column("character_ids", sa.JSON(), nullable=True))
        b.add_column(sa.Column("route_trace", sa.JSON(), nullable=True))

    op.create_table(
        "characters",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("portrait_asset_id", sa.String(36), sa.ForeignKey("assets.id"), nullable=True),
        sa.Column("identity_notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "character_loras",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("character_id", sa.String(36), sa.ForeignKey("characters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("lora_id", sa.String(36), sa.ForeignKey("lora_registry.id"), nullable=False),
        sa.Column("trigger", sa.String(255), nullable=False),
        sa.Column("strength", sa.Float(), nullable=False),
        sa.Column("seed", sa.Integer(), nullable=True),
        sa.Column("is_keeper", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("verified_sample_asset_id", sa.String(36), sa.ForeignKey("assets.id"), nullable=True),
        sa.Column("known_issues", sa.Text(), nullable=True),
        sa.Column("base_model", sa.String(255), nullable=False),
    )
    where = "is_keeper = true" if op.get_bind().dialect.name == "postgresql" else "is_keeper = 1"
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_character_lora_keeper "
        f"ON character_loras (character_id, base_model) WHERE {where}")

    notes = ("v1.6 C6: H3 canvases are the trained sizes (1344x768 is 16:9). 1024x576 and the 768x448 preview "
             "size are withdrawn. 1344x768 is offered and is not VRAM-verified; Phase 0 measured 1024x576 only. "
             "Frames follow 17n+5 from 124 to 345.")
    profiles = sa.table("workflow_profiles", sa.column("profile_key", sa.String),
                        sa.column("legal_resolutions", sa.JSON), sa.column("notes", sa.Text))
    op.execute(profiles.update().where(profiles.c.profile_key == "h3_default").values(
        legal_resolutions=_h3_resolutions(), notes=notes))

    conn = op.get_bind()
    conn.execute(sa.text(
        "UPDATE projects SET resolution_w = 1344, resolution_h = 768 "
        "WHERE resolution_w = 1024 AND resolution_h = 576"))
    conn.execute(sa.text(
        "UPDATE timelines SET resolution_w = 1344, resolution_h = 768 "
        "WHERE resolution_w = 1024 AND resolution_h = 576"))
    # Flag only. storage_path and the files themselves are left alone.
    conn.execute(sa.text(
        "UPDATE assets SET needs_rerender = 1 "
        "WHERE (width = 1024 AND height = 576) OR (width = 768 AND height = 448)"))
    conn.execute(sa.text(
        "UPDATE video_clips SET needs_rerender = 1 WHERE output_asset_id IN "
        "(SELECT id FROM assets WHERE needs_rerender = 1) OR source_asset_id IN "
        "(SELECT id FROM assets WHERE needs_rerender = 1) OR first_frame_asset_id IN "
        "(SELECT id FROM assets WHERE needs_rerender = 1)"))
    flagged = {row[0] for row in conn.execute(sa.text("SELECT id FROM assets WHERE needs_rerender = 1"))}
    if flagged:
        for clip_id, raw in conn.execute(sa.text("SELECT id, preview_asset_ids FROM video_clips")):
            ids = raw if isinstance(raw, list) else (json.loads(raw) if raw else [])
            if any(i in flagged for i in ids or []):
                conn.execute(sa.text("UPDATE video_clips SET needs_rerender = 1 WHERE id = :id"), {"id": clip_id})


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_character_lora_keeper")
    op.drop_table("character_loras")
    op.drop_table("characters")
    with op.batch_alter_table("keyframes") as b:
        b.drop_column("route_trace")
        b.drop_column("character_ids")
    with op.batch_alter_table("video_clips") as b:
        b.drop_column("character_ids")
        b.drop_column("needs_rerender")
    with op.batch_alter_table("assets") as b:
        b.drop_column("needs_rerender")
    with op.batch_alter_table("model_registry") as b:
        b.drop_column("allowed_resolutions")
    profiles = sa.table("workflow_profiles", sa.column("profile_key", sa.String),
                        sa.column("legal_resolutions", sa.JSON), sa.column("notes", sa.Text))
    op.execute(profiles.update().where(profiles.c.profile_key == "h3_default").values(
        legal_resolutions=OLD_H3_RESOLUTIONS, notes=OLD_NOTES))
