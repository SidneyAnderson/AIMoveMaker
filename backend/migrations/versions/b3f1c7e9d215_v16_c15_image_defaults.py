"""v1.6 C15: text-to-image default is MiniMax-H3-Image, else Z-Image Turbo; Krea 2 Turbo is optional.

The h3_default profile was seeded with default_image_model_key="krea_2_turbo" (phase 1). The owner decided on
December 6, 2026 that Krea is no longer a default. Only that seeded value is changed; any other value an Admin set
is left alone.

Revision ID: b3f1c7e9d215
Revises: a16c0d5e8b71
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b3f1c7e9d215"
down_revision: Union[str, None] = "a16c0d5e8b71"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text(
        "UPDATE workflow_profiles SET default_image_model_key = 'z_image_turbo' "
        "WHERE profile_key = 'h3_default' AND default_image_model_key = 'krea_2_turbo'"))


def downgrade() -> None:
    op.execute(sa.text(
        "UPDATE workflow_profiles SET default_image_model_key = 'krea_2_turbo' "
        "WHERE profile_key = 'h3_default' AND default_image_model_key = 'z_image_turbo'"))
