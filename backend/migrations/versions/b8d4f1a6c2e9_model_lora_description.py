"""Plain-text description on every model and LoRA.

model_registry.description and lora_registry.description (nullable Text): what the entry is and when the app uses it.
NULL means not written yet; the app fills it at start (backend/descriptions.py backfill) from the shipped pack text,
the import's Civitai / Hugging Face metadata, or the character link. An empty string means the user cleared it.

Revision ID: b8d4f1a6c2e9
Revises: a7c3e9d1b4f2
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b8d4f1a6c2e9"
down_revision: Union[str, None] = "a7c3e9d1b4f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("model_registry", sa.Column("description", sa.Text(), nullable=True))
    op.add_column("lora_registry", sa.Column("description", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("lora_registry") as batch:
        batch.drop_column("description")
    with op.batch_alter_table("model_registry") as batch:
        batch.drop_column("description")
