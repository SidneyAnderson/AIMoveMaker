"""Live render progress: stage label and heartbeat on jobs.

jobs: progress_stage (e.g. 'loading H3', 'denoising', 'decoding', 'saving') and last_progress_at, the time of the
last progress report or heartbeat. The API marks a running job progress_stale when the heartbeat is older than
JOB_PROGRESS_STALE_S. current_step, total_steps and eta_seconds already exist.

Revision ID: a7c3e9d1b4f2
Revises: f6c2a8d4e1b7
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7c3e9d1b4f2"
down_revision: Union[str, None] = "f6c2a8d4e1b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("progress_stage", sa.String(160), nullable=True))
    op.add_column("jobs", sa.Column("last_progress_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("jobs") as batch:
        batch.drop_column("last_progress_at")
        batch.drop_column("progress_stage")
