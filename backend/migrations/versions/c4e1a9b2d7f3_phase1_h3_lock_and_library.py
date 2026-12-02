"""Phase 1: H3 project lock, workflow profiles, library visibility, routing fields.

PRD addendum v1.4 Sections A4.4, A5.3, A6.3, A7.2, A8.4, A11, as amended by v1.5 (MiniMax H3 only).

Backfill policy (v1.5 B2-04, replaces v1.4 A11.3): existing projects get core_video_model = NULL and
workflow_profile_id = NULL ("unassigned"). They keep their storyboard, timeline and assets. Video generation is
refused with core_model_required until an Admin assigns minimax_h3 and a profile once through
POST /projects/{id}/assign-core-model. minimax_h3 is NOT assigned silently.

Library backfill (v1.4 A11.3): existing ModelRegistry / LoRARegistry rows get visibility='global',
owner_id=added_by, layout='standard_diffusers'. v1 video rows with architecture 'ltxv' or 'wan' are set
is_active=false (v1.5 B2-05); no rows are deleted.

Seeds the shipped workflow profile h3_default (v1.5 B3).

Revision ID: c4e1a9b2d7f3
Revises: 9b0f7d2c4a91
Create Date: 2026-12-02 00:00:00.000000
"""
import uuid
from datetime import datetime, timezone
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c4e1a9b2d7f3"
down_revision: Union[str, None] = "9b0f7d2c4a91"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Values are copied here (not imported) so the migration stays fixed if backend constants change later.
ENUMS = {
    "core_video_model_enum": ("minimax_h3",),
    "h3_base_variant_enum": ("turbo4", "turbo8", "quality"),
    "h3_partition_enum": ("fl2va", "ref2va"),
    "visibility_enum": ("global", "user"),
    "frame_count_rule_enum": ("any", "series_17n_plus_5", "custom"),
    "model_role_enum": ("generator", "text_encoder", "video_vae", "audio_vae", "latent_upscaler", "other"),
    "model_layout_enum": ("standard_diffusers", "comfyui_packed", "comfyui_quant", "unknown"),
    "quant_format_enum": ("bf16", "fp16", "fp8", "nvfp4", "other"),
    "original_disposition_enum": ("pending", "deleted", "kept_moved", "kept_in_place", "not_applicable"),
    "license_auth_status_enum": ("not_required", "required_missing", "recorded"),
    "image_role_enum": ("t2i", "edit", "both", "training_base"),
    "lora_partition_enum": ("fl2va", "ref2va", "both", "n_a"),
    "lora_slot_enum": ("stage12", "upscale", "vocal", "general"),
    "lora_key_layout_enum": ("diffusers", "comfyui", "kohya", "peft", "ai_toolkit", "unknown"),
    "core_operation_enum": ("generate_shot", "continue_shot", "edit_shot", "keep_consistent", "restore_refine"),
    "force_audio_mode_enum": ("off", "mux_only", "latent_lock"),
}
NEW_JOB_TYPES = ("model_import", "model_scan", "sample_render", "video_preview", "latent_upscale",
                 "video_upscale", "video_continuation", "dialogue_generation", "seam_grade")
NEW_VIDEO_MODES = ("t2va", "fl2va", "ref2va")


def _pg(bind) -> bool:
    return bind.dialect.name == "postgresql"


def _enum(bind, name: str):
    """Native enum on PostgreSQL (type created up front), VARCHAR elsewhere, as in 9b0f7d2c4a91."""
    values = ENUMS[name]
    if _pg(bind):
        return sa.Enum(*values, name=name, create_type=False)
    return sa.String(length=max(len(v) for v in values) + 4)


H3_DEFAULT_PROFILE = {
    "profile_key": "h3_default",
    "display_name": "MiniMax H3",
    "core_video_model": "minimax_h3",
    "supported_modes": ["t2va", "fl2va", "ref2va"],
    # v1.5 B3-02: the one measured native tuple (Phase 0: 1024x576, 124 frames, 24 fps, with audio).
    "legal_resolutions": [
        {"width": 1024, "height": 576, "megapixels": 0.59, "label": "1024x576 (16:9)", "stage": "native",
         "is_verified": True},
    ],
    "legal_fps": [24],
    "frame_count_rule": "series_17n_plus_5",
    "custom_frame_rule": None,
    "blocked_combinations": [],
    "scheduler_schema": {"video_shift": {"default": 12.0}, "audio_shift": {"default": 3.0}},
    "hides_cfg_scale": True,
    "joint_audio": True,
    "native_audio_hz": 32000,
    "is_verified": False,
    "notes": ("Phase 0 measured 1024x576, 124 frames, 24 fps on the RTX 5090 (FL2VA 24.62 GB, Ref2VA 27.53 GB). "
              "Other resolutions and frame counts follow the 17n+5 rule but are unverified."),
    "default_image_model_key": "krea_2_turbo",
    "default_image_edit_model_key": "flux_3_image_klein",
}


def upgrade() -> None:
    bind = op.get_bind()
    if _pg(bind):
        for name, values in ENUMS.items():
            sa.Enum(*values, name=name).create(bind, checkfirst=True)
        # Adding values to existing enum types (PostgreSQL 12+ allows this inside a transaction).
        for v in NEW_JOB_TYPES:
            op.execute(f"ALTER TYPE job_type_enum ADD VALUE IF NOT EXISTS '{v}'")
        for v in NEW_VIDEO_MODES:
            op.execute(f"ALTER TYPE video_mode_enum ADD VALUE IF NOT EXISTS '{v}'")

    # --- workflow_profiles ---
    profiles = op.create_table(
        "workflow_profiles",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("profile_key", sa.String(100), nullable=False, unique=True),
        sa.Column("display_name", sa.String(255), nullable=False),
        sa.Column("core_video_model", _enum(bind, "core_video_model_enum"), nullable=False),
        sa.Column("supported_modes", sa.JSON(), nullable=False),
        sa.Column("legal_resolutions", sa.JSON(), nullable=False),
        sa.Column("legal_fps", sa.JSON(), nullable=False),
        sa.Column("frame_count_rule", _enum(bind, "frame_count_rule_enum"), nullable=False),
        sa.Column("custom_frame_rule", sa.JSON(), nullable=True),
        sa.Column("blocked_combinations", sa.JSON(), nullable=False),
        sa.Column("scheduler_schema", sa.JSON(), nullable=False),
        sa.Column("hides_cfg_scale", sa.Boolean(), nullable=False),
        sa.Column("joint_audio", sa.Boolean(), nullable=False),
        sa.Column("native_audio_hz", sa.Integer(), nullable=True),
        sa.Column("is_verified", sa.Boolean(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("default_image_model_key", sa.String(100), nullable=True),
        sa.Column("default_image_edit_model_key", sa.String(100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    now = datetime.now(timezone.utc)
    op.bulk_insert(profiles, [{"id": str(uuid.uuid4()), "created_at": now, "updated_at": now, **H3_DEFAULT_PROFILE}])

    # --- model_scan_roots ---
    op.create_table(
        "model_scan_roots",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("visibility_default", _enum(bind, "visibility_enum"), nullable=False),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
    )

    # --- projects: lock fields, nullable for legacy rows (B2-04) ---
    with op.batch_alter_table("projects") as b:
        b.add_column(sa.Column("core_video_model", _enum(bind, "core_video_model_enum"), nullable=True))
        b.add_column(sa.Column("workflow_profile_id", sa.String(36), nullable=True))
        b.add_column(sa.Column("h3_base_variant", _enum(bind, "h3_base_variant_enum"), nullable=True))
        b.create_foreign_key("fk_projects_workflow_profile", "workflow_profiles", ["workflow_profile_id"], ["id"])

    # --- model_registry ---
    with op.batch_alter_table("model_registry") as b:
        b.add_column(sa.Column("visibility", _enum(bind, "visibility_enum"), nullable=False,
                               server_default="global"))
        b.add_column(sa.Column("owner_id", sa.String(36), nullable=True))
        b.add_column(sa.Column("core_video_model", _enum(bind, "core_video_model_enum"), nullable=True))
        b.add_column(sa.Column("base_model", sa.String(255), nullable=True))
        b.add_column(sa.Column("role", _enum(bind, "model_role_enum"), nullable=False, server_default="generator"))
        b.add_column(sa.Column("layout", _enum(bind, "model_layout_enum"), nullable=False,
                               server_default="standard_diffusers"))
        b.add_column(sa.Column("quant_format", _enum(bind, "quant_format_enum"), nullable=True))
        b.add_column(sa.Column("lora_compatibility_notes", sa.Text(), nullable=True))
        b.add_column(sa.Column("companion_requirements", sa.JSON(), nullable=False, server_default="[]"))
        b.add_column(sa.Column("source_layout", _enum(bind, "model_layout_enum"), nullable=True))
        b.add_column(sa.Column("source_sha256", sa.String(64), nullable=True))
        b.add_column(sa.Column("import_job_id", sa.String(36), nullable=True))
        b.add_column(sa.Column("original_disposition", _enum(bind, "original_disposition_enum"), nullable=False,
                               server_default="not_applicable"))
        b.add_column(sa.Column("original_archive_path", sa.Text(), nullable=True))
        b.add_column(sa.Column("machine_key", sa.String(100), nullable=True))
        b.add_column(sa.Column("h3_partition", _enum(bind, "h3_partition_enum"), nullable=True))
        b.add_column(sa.Column("h3_base_variant", _enum(bind, "h3_base_variant_enum"), nullable=True))
        b.add_column(sa.Column("fits_target_vram", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("peak_vram_gb", sa.Float(), nullable=True))
        b.add_column(sa.Column("load_time_sec", sa.Float(), nullable=True))
        b.add_column(sa.Column("phase0_result", sa.String(255), nullable=True))
        b.add_column(sa.Column("license_spdx_or_name", sa.String(255), nullable=True))
        b.add_column(sa.Column("license_authorization_status", _enum(bind, "license_auth_status_enum"),
                               nullable=False, server_default="not_required"))
        b.add_column(sa.Column("image_role", _enum(bind, "image_role_enum"), nullable=True))
        b.create_foreign_key("fk_model_registry_owner", "users", ["owner_id"], ["id"])
        b.create_foreign_key("fk_model_registry_import_job", "jobs", ["import_job_id"], ["id"])
        b.create_unique_constraint("uq_model_registry_machine_key", ["machine_key"])
    op.execute("UPDATE model_registry SET owner_id = added_by WHERE owner_id IS NULL")
    op.execute("UPDATE model_registry SET is_active = false WHERE architecture IN ('ltxv', 'wan')")

    # --- lora_registry ---
    with op.batch_alter_table("lora_registry") as b:
        b.add_column(sa.Column("visibility", _enum(bind, "visibility_enum"), nullable=False,
                               server_default="global"))
        b.add_column(sa.Column("owner_id", sa.String(36), nullable=True))
        b.add_column(sa.Column("core_video_model", _enum(bind, "core_video_model_enum"), nullable=True))
        b.add_column(sa.Column("base_model", sa.String(255), nullable=True))
        b.add_column(sa.Column("target_partition", _enum(bind, "lora_partition_enum"), nullable=False,
                               server_default="n_a"))
        b.add_column(sa.Column("default_slot", _enum(bind, "lora_slot_enum"), nullable=False,
                               server_default="general"))
        b.add_column(sa.Column("lora_compatibility_notes", sa.Text(), nullable=True))
        b.add_column(sa.Column("recommended_weight", sa.Float(), nullable=True))
        b.add_column(sa.Column("key_layout", _enum(bind, "lora_key_layout_enum"), nullable=False,
                               server_default="unknown"))
        b.add_column(sa.Column("converted", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.add_column(sa.Column("original_disposition", _enum(bind, "original_disposition_enum"), nullable=False,
                               server_default="not_applicable"))
        b.create_foreign_key("fk_lora_registry_owner", "users", ["owner_id"], ["id"])
    op.execute("UPDATE lora_registry SET owner_id = added_by WHERE owner_id IS NULL")

    # --- jobs ---
    with op.batch_alter_table("jobs") as b:
        b.add_column(sa.Column("celery_queue", sa.String(50), nullable=True))
        b.add_column(sa.Column("core_operation", _enum(bind, "core_operation_enum"), nullable=True))
        b.add_column(sa.Column("route_trace", sa.JSON(), nullable=True))

    # --- video_clips ---
    with op.batch_alter_table("video_clips") as b:
        b.add_column(sa.Column("core_operation", _enum(bind, "core_operation_enum"), nullable=True))
        b.add_column(sa.Column("reference_asset_ids", sa.JSON(), nullable=False, server_default="[]"))
        b.add_column(sa.Column("first_frame_asset_id", sa.String(36), nullable=True))
        b.add_column(sa.Column("last_frame_asset_id", sa.String(36), nullable=True))
        b.add_column(sa.Column("force_audio_asset_id", sa.String(36), nullable=True))
        b.add_column(sa.Column("force_audio_mode", _enum(bind, "force_audio_mode_enum"), nullable=False,
                               server_default="off"))
        b.add_column(sa.Column("video_shift", sa.Float(), nullable=True))
        b.add_column(sa.Column("audio_shift", sa.Float(), nullable=True))
        b.add_column(sa.Column("output_audio_asset_id", sa.String(36), nullable=True))
        b.add_column(sa.Column("edit_in_ms", sa.Integer(), nullable=True))
        b.add_column(sa.Column("edit_out_ms", sa.Integer(), nullable=True))
        for col in ("first_frame_asset_id", "last_frame_asset_id", "force_audio_asset_id", "output_audio_asset_id"):
            b.create_foreign_key(f"fk_video_clips_{col}", "assets", [col], ["id"])


def downgrade() -> None:
    bind = op.get_bind()
    with op.batch_alter_table("video_clips") as b:
        for col in ("first_frame_asset_id", "last_frame_asset_id", "force_audio_asset_id", "output_audio_asset_id"):
            b.drop_constraint(f"fk_video_clips_{col}", type_="foreignkey")
        for col in ("edit_out_ms", "edit_in_ms", "output_audio_asset_id", "audio_shift", "video_shift",
                    "force_audio_mode", "force_audio_asset_id", "last_frame_asset_id", "first_frame_asset_id",
                    "reference_asset_ids", "core_operation"):
            b.drop_column(col)
    with op.batch_alter_table("jobs") as b:
        for col in ("route_trace", "core_operation", "celery_queue"):
            b.drop_column(col)
    with op.batch_alter_table("lora_registry") as b:
        b.drop_constraint("fk_lora_registry_owner", type_="foreignkey")
        for col in ("original_disposition", "converted", "key_layout", "recommended_weight",
                    "lora_compatibility_notes", "default_slot", "target_partition", "base_model",
                    "core_video_model", "owner_id", "visibility"):
            b.drop_column(col)
    # Rows deactivated by upgrade (ltxv / wan) are left inactive: their earlier state is not recorded.
    with op.batch_alter_table("model_registry") as b:
        b.drop_constraint("uq_model_registry_machine_key", type_="unique")
        b.drop_constraint("fk_model_registry_import_job", type_="foreignkey")
        b.drop_constraint("fk_model_registry_owner", type_="foreignkey")
        for col in ("image_role", "license_authorization_status", "license_spdx_or_name", "phase0_result",
                    "load_time_sec", "peak_vram_gb", "fits_target_vram", "h3_base_variant", "h3_partition",
                    "machine_key", "original_archive_path", "original_disposition", "import_job_id",
                    "source_sha256", "source_layout", "companion_requirements", "lora_compatibility_notes",
                    "quant_format", "layout", "role", "base_model", "core_video_model", "owner_id", "visibility"):
            b.drop_column(col)
    with op.batch_alter_table("projects") as b:
        b.drop_constraint("fk_projects_workflow_profile", type_="foreignkey")
        for col in ("h3_base_variant", "workflow_profile_id", "core_video_model"):
            b.drop_column(col)
    op.drop_table("model_scan_roots")
    op.drop_table("workflow_profiles")
    if _pg(bind):
        # Values added to job_type_enum and video_mode_enum cannot be removed in PostgreSQL; they stay unused.
        for name, values in ENUMS.items():
            sa.Enum(*values, name=name).drop(bind, checkfirst=True)
