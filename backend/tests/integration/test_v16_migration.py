"""v1.6 migration: 1024x576 projects move to 1344x768 and old media is flagged, not rewritten."""
import hashlib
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
                            capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stderr or result.stdout


def _fill(conn, table: str, values: dict) -> None:
    info = conn.execute(f"PRAGMA table_info({table})").fetchall()
    cols = {}
    for _cid, name, coltype, notnull, default, _pk in info:
        if name in values:
            cols[name] = values[name]
            continue
        if not notnull or default is not None:
            continue
        kind = (coltype or "").upper()
        if "INT" in kind or kind in ("BOOLEAN", "FLOAT", "REAL", "NUMERIC"):
            cols[name] = 0
        elif "JSON" in kind:
            cols[name] = "[]"
        else:
            cols[name] = "x"
    names = list(cols)
    conn.execute(
        f"INSERT INTO {table} ({', '.join(chr(34) + n + chr(34) for n in names)}) "
        f"VALUES ({', '.join('?' for _ in names)})",
        [cols[n] for n in names])


def test_1024_projects_migrate_and_old_files_stay_byte_for_byte(tmp_path):
    db = tmp_path / "v16.db"
    media = tmp_path / "old.png"
    payload = b"not-a-real-png-but-do-not-touch"
    media.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    _alembic(db, "upgrade", "d2a6c4e8f1b5")

    user_id, project_id, other_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    timeline_id, track_id = str(uuid.uuid4()), str(uuid.uuid4())
    old_asset, preview_asset, current_asset = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    clip_id = str(uuid.uuid4())
    with sqlite3.connect(db) as conn:
        _fill(conn, "users", {
            "id": user_id, "email": "a@x", "full_name": "A", "password_hash": "h", "global_role": "admin",
            "is_active": 1, "auto_save_interval_s": 300, "approval_state": "approved",
            "force_password_change": 0, "created_at": "2026-01-01"})
        _fill(conn, "projects", {
            "id": project_id, "title": "Old film", "state": "draft", "created_by": user_id,
            "fps": 24, "resolution_w": 1024, "resolution_h": 576,
            "created_at": "2026-01-01", "updated_at": "2026-01-01"})
        _fill(conn, "projects", {
            "id": other_id, "title": "Already trained", "state": "draft", "created_by": user_id,
            "fps": 24, "resolution_w": 1280, "resolution_h": 720,
            "created_at": "2026-01-01", "updated_at": "2026-01-01"})
        _fill(conn, "timelines", {
            "id": timeline_id, "project_id": project_id, "duration_ms": 0, "fps": 24,
            "resolution_w": 1024, "resolution_h": 576, "created_at": "2026-01-01", "updated_at": "2026-01-01"})
        _fill(conn, "tracks", {
            "id": track_id, "timeline_id": timeline_id, "type": "video", "name": "V", "order": 0,
            "muted": 0, "locked": 0, "visible": 1})
        for asset_id, width, height in (
                (old_asset, 1024, 576), (preview_asset, 768, 448), (current_asset, 1344, 768)):
            _fill(conn, "assets", {
                "id": asset_id, "project_id": project_id, "type": "image", "subtype": "still",
                "storage_path": str(media), "mime_type": "image/png", "width": width, "height": height,
                "file_size_bytes": len(payload), "created_at": "2026-01-01"})
        _fill(conn, "video_clips", {
            "id": clip_id, "track_id": track_id, "start_ms": 0, "end_ms": 1000, "order": 0,
            "output_asset_id": old_asset, "render_state": "done", "mode": "i2v",
            "reference_asset_ids": "[]", "lora_stack": "[]", "seed": 1, "params": "{}",
            "preview_asset_ids": f'["{preview_asset}"]'})

    _alembic(db, "upgrade", "head")
    assert media.read_bytes() == payload and hashlib.sha256(media.read_bytes()).hexdigest() == digest
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT resolution_w, resolution_h FROM projects WHERE id=?",
                            (project_id,)).fetchone() == (1344, 768)
        assert conn.execute("SELECT resolution_w, resolution_h FROM timelines WHERE id=?",
                            (timeline_id,)).fetchone() == (1344, 768)
        assert conn.execute("SELECT resolution_w, resolution_h FROM projects WHERE id=?",
                            (other_id,)).fetchone() == (1280, 720)
        flags = dict(conn.execute("SELECT id, needs_rerender FROM assets"))
        assert flags[old_asset] == 1 and flags[preview_asset] == 1 and flags[current_asset] == 0
        assert conn.execute("SELECT needs_rerender FROM video_clips WHERE id=?", (clip_id,)).fetchone() == (1,)
        assert conn.execute("SELECT storage_path FROM assets WHERE id=?", (old_asset,)).fetchone()[0] == str(media)
