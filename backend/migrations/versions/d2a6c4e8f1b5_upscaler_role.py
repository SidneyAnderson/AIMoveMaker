"""Model role `upscaler` for the registered spatial video upscaler (RelayVSR X2; v1.4 EDIT-05).

Revision ID: d2a6c4e8f1b5
Revises: c9e5a1b7d3f8
Create Date: 2026-12-02 16:00:00.000000
"""
from typing import Sequence, Union

from alembic import op

revision: str = "d2a6c4e8f1b5"
down_revision: Union[str, None] = "c9e5a1b7d3f8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TYPE model_role_enum ADD VALUE IF NOT EXISTS 'upscaler'")


def downgrade() -> None:
    # PostgreSQL cannot drop an enum value; it stays unused after a downgrade. SQLite stores the role as text.
    pass
