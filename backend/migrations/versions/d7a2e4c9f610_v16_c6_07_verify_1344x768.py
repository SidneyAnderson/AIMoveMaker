"""v1.6 C6-07: mark H3 1344x768 as VRAM-verified.

Measured on MesaAI (RTX 5090 32 GB) on December 7, 2026 with C16-07 transformer block streaming: FL2VA, Ref2VA
with one, two, four and six references, a 22-frame-overlap continuation and Ref2VA with three LoRAs, all at 124
frames on turbo4 under the 28.8 GB line (PRD/results/v1.6_GPU_Test_Run_2026-12-07.md). Only the 1344x768 entry
changes; other sizes stay unverified.

Revision ID: d7a2e4c9f610
Revises: b3f1c7e9d215
"""
import json
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d7a2e4c9f610"
down_revision: Union[str, None] = "b3f1c7e9d215"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _set(rows, value):
    changed = False
    for r in rows or []:
        if isinstance(r, dict) and r.get("width") == 1344 and r.get("height") == 768 and "is_verified" in r:
            if r["is_verified"] != value:
                r["is_verified"] = value
                changed = True
    return changed


def _apply(value: bool) -> None:
    conn = op.get_bind()
    # Only H3 resolution lists carry is_verified, so every list with a 1344x768 is_verified entry is H3's.
    for table, key_col, col in (
        ("workflow_profiles", "id", "legal_resolutions"),
        ("model_registry", "id", "allowed_resolutions"),
    ):
        rows = conn.execute(sa.text(f"SELECT {key_col}, {col} FROM {table}")).fetchall()
        for row_id, raw in rows:
            if raw is None:
                continue
            data = json.loads(raw) if isinstance(raw, str) else raw
            if _set(data, value):
                conn.execute(sa.text(f"UPDATE {table} SET {col} = :v WHERE {key_col} = :i"),
                             {"v": json.dumps(data), "i": row_id})


def upgrade() -> None:
    _apply(True)


def downgrade() -> None:
    _apply(False)
