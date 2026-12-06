"""Phase 1 migration (c4e1a9b2d7f3): upgrade, legacy backfill (v1.5 B2-04/B2-05), seeded profile, downgrade."""
import json
import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def _alembic(db_path: Path, *args: str) -> None:
    env = os.environ.copy()
    env.update({"DATABASE_URL": f"sqlite+aiosqlite:///{db_path.as_posix()}", "SECRET_KEY": "test-secret",
                "ENVIRONMENT": "test"})
    result = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=REPO, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr


def _columns(conn, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def test_phase1_migration_backfill_and_roundtrip(tmp_path):
    db = tmp_path / "phase1.db"
    _alembic(db, "upgrade", "9b0f7d2c4a91")  # v1 schema

    user_id, project_id = str(uuid.uuid4()), str(uuid.uuid4())
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO users (id, email, full_name, password_hash, global_role, is_active, auto_save_interval_s, "
            "approval_state, force_password_change, created_at) VALUES (?, 'a@x', 'A', 'h', 'admin', 1, 300, "
            "'approved', 0, '2026-01-01')", (user_id,))
        conn.execute(
            "INSERT INTO projects (id, title, state, created_by, fps, resolution_w, resolution_h, created_at, "
            "updated_at) VALUES (?, 'Legacy', 'draft', ?, 24, 1280, 720, '2026-01-01', '2026-01-01')",
            (project_id, user_id))
        for name, arch in (("wan22", "wan"), ("ltx", "ltxv"), ("sdxl", "sdxl")):
            conn.execute(
                "INSERT INTO model_registry (id, name, display_name, type, architecture, vram_floor_mb, "
                "vram_recommended_mb, supports_cpu_offload, supports_fp8, supports_fp16, param_schema, "
                "compatible_lora_architectures, lora_weight_min, lora_weight_max, max_lora_stack_size, storage_path, "
                "added_by, added_at, is_active) VALUES (?, ?, ?, 'video', ?, 1, 1, 0, 0, 1, '{}', '[]', 0, 2, 5, "
                "'/x', ?, '2026-01-01', 1)", (str(uuid.uuid4()), name, name, arch, user_id))

    _alembic(db, "upgrade", "head")
    with sqlite3.connect(db) as conn:
        assert {"core_video_model", "workflow_profile_id", "h3_base_variant"} <= _columns(conn, "projects")
        # Legacy project stays unassigned (v1.5 B2-04): minimax_h3 is not assigned silently.
        row = conn.execute("SELECT core_video_model, workflow_profile_id FROM projects WHERE id=?",
                           (project_id,)).fetchone()
        assert row == (None, None)
        # Library backfill: owner = added_by, visibility global; LTX/Wan rows inactive (B2-05).
        rows = dict(conn.execute("SELECT architecture, is_active FROM model_registry").fetchall())
        assert rows == {"wan": 0, "ltxv": 0, "sdxl": 1}
        assert conn.execute("SELECT DISTINCT visibility, owner_id FROM model_registry").fetchall() == [
            ("global", user_id)]
        prof = conn.execute("SELECT profile_key, core_video_model, frame_count_rule, legal_resolutions, "
                            "hides_cfg_scale, native_audio_hz FROM workflow_profiles").fetchall()
        assert len(prof) == 1
        key, family, rule, resolutions, hides_cfg, audio_hz = prof[0]
        assert (key, family, rule, hides_cfg, audio_hz) == ("h3_default", "minimax_h3", "series_17n_plus_5", 1,
                                                            32000)
        loaded = json.loads(resolutions)
        assert loaded[0]["width"] == 1344 and loaded[0]["is_verified"] is False
        assert not any(r["width"] == 1024 and r["height"] == 576 for r in loaded)
        assert {"celery_queue", "core_operation", "route_trace"} <= _columns(conn, "jobs")
        assert {"core_operation", "reference_asset_ids", "edit_in_ms"} <= _columns(conn, "video_clips")

    _alembic(db, "downgrade", "9b0f7d2c4a91")
    with sqlite3.connect(db) as conn:
        assert "core_video_model" not in _columns(conn, "projects")
        assert "visibility" not in _columns(conn, "model_registry")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "workflow_profiles" not in tables and "model_scan_roots" not in tables
        assert conn.execute("SELECT title FROM projects").fetchone() == ("Legacy",)  # data kept

    _alembic(db, "upgrade", "head")  # re-upgrade after rollback
