"""Phase 1: library scan findings; system-scoped jobs.

- model_scan_findings: artifacts found by a recursive scan (v1.4 LIB-03, LIB-04), offered for registration.
- jobs.project_id becomes nullable and source_entity_type gains 'library', so scans and imports (system-scoped,
  v1.4 A4.2) are ordinary Job rows with progress on /ws/jobs/{job_id} (LIB-07). Existing rows are unchanged.

Downgrade deletes library jobs (they have no project) before restoring NOT NULL.

Revision ID: d7a3f0c815e2
Revises: c4e1a9b2d7f3
Create Date: 2026-12-02 00:00:01.000000
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d7a3f0c815e2"
down_revision: Union[str, None] = "c4e1a9b2d7f3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FINDING_LAYOUTS = ("standard_diffusers", "comfyui_packed", "comfyui_quant", "lora", "companion", "unknown")


def upgrade() -> None:
    bind = op.get_bind()
    pg = bind.dialect.name == "postgresql"
    if pg:
        sa.Enum(*FINDING_LAYOUTS, name="finding_layout_enum").create(bind, checkfirst=True)
        op.execute("ALTER TYPE source_entity_type_enum ADD VALUE IF NOT EXISTS 'library'")
    layout_type = sa.Enum(*FINDING_LAYOUTS, name="finding_layout_enum", create_type=False) if pg else sa.String(24)

    op.create_table(
        "model_scan_findings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("scan_job_id", sa.String(36), sa.ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("root_id", sa.String(36), sa.ForeignKey("model_scan_roots.id"), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("mtime", sa.Float(), nullable=True),
        sa.Column("detected_layout", layout_type, nullable=False),
        sa.Column("role", sa.String(50), nullable=True),
        sa.Column("quant_format", sa.String(20), nullable=True),
        sa.Column("tensor_count", sa.Integer(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("registered_model_id", sa.String(36), sa.ForeignKey("model_registry.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    with op.batch_alter_table("jobs") as b:
        b.alter_column("project_id", existing_type=sa.String(36), nullable=True)


def downgrade() -> None:
    bind = op.get_bind()
    op.drop_table("model_scan_findings")
    op.execute("DELETE FROM jobs WHERE project_id IS NULL")
    with op.batch_alter_table("jobs") as b:
        b.alter_column("project_id", existing_type=sa.String(36), nullable=False)
    if bind.dialect.name == "postgresql":
        sa.Enum(*FINDING_LAYOUTS, name="finding_layout_enum").drop(bind, checkfirst=True)
