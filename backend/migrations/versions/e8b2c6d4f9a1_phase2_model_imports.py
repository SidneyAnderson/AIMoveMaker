"""Phase 2: model_imports (PRD addendum v1.4 Section A6.3.2).

Revision ID: e8b2c6d4f9a1
Revises: d7a3f0c815e2
Create Date: 2026-12-02 06:30:00.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e8b2c6d4f9a1"
down_revision: Union[str, None] = "d7a3f0c815e2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ENUMS = {
    "import_source_enum": ("civitai", "local", "huggingface"),
    "import_layout_enum": ("standard_diffusers", "comfyui_packed", "comfyui_quant", "lora", "unknown"),
    "import_target_quant_enum": ("fp8", "nvfp4", "none"),
    "import_runtime_enum": ("diffusers", "sglang"),
    "import_status_enum": ("staged", "detecting", "converting", "quantizing", "safety_gate",
                           "awaiting_disposition", "registered", "failed", "cancelled"),
}


def _t(bind, name):
    if bind.dialect.name == "postgresql":
        return sa.Enum(*ENUMS[name], name=name, create_type=False)
    return sa.String(max(len(v) for v in ENUMS[name]) + 4)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for name, values in ENUMS.items():
            sa.Enum(*values, name=name).create(bind, checkfirst=True)
    op.create_table(
        "model_imports",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("jobs.id"), nullable=False),
        sa.Column("imported_by", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("source", _t(bind, "import_source_enum"), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("civitai_id", sa.String(100), nullable=True),
        sa.Column("civitai_version_id", sa.String(100), nullable=True),
        sa.Column("local_path", sa.Text(), nullable=True),
        sa.Column("detected_layout", _t(bind, "import_layout_enum"), nullable=True),
        sa.Column("target_quant", _t(bind, "import_target_quant_enum"), nullable=False),
        sa.Column("target_runtime", _t(bind, "import_runtime_enum"), nullable=False),
        sa.Column("status", _t(bind, "import_status_enum"), nullable=False),
        sa.Column("model_id", sa.String(36), sa.ForeignKey("model_registry.id"), nullable=True),
        sa.Column("lora_id", sa.String(36), sa.ForeignKey("lora_registry.id"), nullable=True),
        sa.Column("gate_passed", sa.Boolean(), nullable=False),
        sa.Column("gate_log", sa.Text(), nullable=True),
        sa.Column("error_code", sa.String(100), nullable=True),
        sa.Column("options", sa.JSON(), nullable=False),
        sa.Column("source_metadata", sa.JSON(), nullable=False),
        sa.Column("artifact_path", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    bind = op.get_bind()
    op.drop_table("model_imports")
    if bind.dialect.name == "postgresql":
        for name, values in ENUMS.items():
            sa.Enum(*values, name=name).drop(bind, checkfirst=True)
