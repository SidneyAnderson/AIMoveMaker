"""Run one H3 core-operation job on a Vast.ai instance with the same pipeline code (v1 PRD 9.5).

The local worker sends `payload.json`: the job, its rows (project, clip, assets, registry and LoRA rows) with file
paths already pointing at the instance, and the instance's directories. This module rebuilds those rows in a
SQLite file on the instance, runs `h3_tasks.execute_job`, and prints JSON lines: progress events while it runs and
one `result` event with the rows the run changed or created. The local worker applies that result.

    python -m backend.remote_run /workspace/aimm/payload.json
"""
import json
import sys
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Callable

from sqlalchemy import DateTime, Numeric, create_engine
from sqlalchemy.orm import Session

TABLES = ("users", "workflow_profiles", "projects", "timelines", "tracks", "assets", "model_registry",
          "lora_registry", "video_clips", "audio_clips", "jobs")


def row_to_dict(row) -> dict:
    """A row as plain JSON values. Numeric columns come back from the database as Decimal (a job's cost estimate),
    which json cannot write: the eleventh live run rendered its shot and then lost it on exactly that."""
    out = {}
    for c in row.__table__.columns:
        v = getattr(row, c.name)
        if isinstance(v, datetime):
            v = v.isoformat()
        elif isinstance(v, Decimal):
            v = float(v)
        out[c.name] = v
    return out


def _plain(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def to_line(event: dict) -> str:
    """One event as one JSON line. Never raises on a value type: losing a finished render to a serialization error
    costs real money on a rented instance."""
    return json.dumps(event, default=_plain)


def dict_to_row(model, data: dict):
    values = {}
    for c in model.__table__.columns:
        if c.name not in data:
            continue
        v = data[c.name]
        if isinstance(c.type, DateTime) and isinstance(v, str):
            v = datetime.fromisoformat(v)
        elif isinstance(c.type, Numeric) and isinstance(v, (str, float, int)) and not isinstance(v, bool):
            v = Decimal(str(v))
        values[c.name] = v
    return model(**values)


def model_for(table: str):
    import backend.models  # noqa: F401  (registers every model)
    from backend.database import Base

    for mapper in Base.registry.mappers:
        if getattr(mapper.class_, "__tablename__", None) == table:
            return mapper.class_
    raise KeyError(table)


@contextmanager
def _settings(**overrides):
    from backend.config import get_settings

    s = get_settings()
    old = {k: getattr(s, k) for k in overrides}
    for k, v in overrides.items():
        setattr(s, k, v)
    try:
        yield s
    finally:
        for k, v in old.items():
            setattr(s, k, v)


def run_payload(payload: dict, emit: Callable[[dict], None] = lambda e: print(to_line(e), flush=True),
                runtime_factory=None) -> dict:
    from backend.database import Base
    from backend.models.asset import Asset
    from backend.models.job import Job
    from backend.models.video_clip import VideoClip
    from backend.tasks.h3_tasks import execute_job

    root = Path(payload["remote_root"])
    db_path = root / "remote.db"
    db_path.unlink(missing_ok=True)
    engine = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        for table in TABLES:
            for data in payload["rows"].get(table, []):
                s.add(dict_to_row(model_for(table), data))
            s.flush()
        s.commit()

    with _settings(STORAGE_BASE_PATH=str(root / "storage"), H3_MODEL_DIR=payload["h3_model_dir"],
                   DATABASE_URL=f"sqlite+aiosqlite:///{db_path}", H3_WARM_WORKER=False), Session(engine) as s:
        out = execute_job(s, payload["job_id"], payload["family"], payload["operation"], payload["request"],
                          publish=lambda job_id, pct, step, total: emit({"event": "progress", "pct": pct}),
                          runtime_factory=runtime_factory)
        job = s.get(Job, payload["job_id"])
        clip_id = payload["request"].get("clip_id")
        clip = s.get(VideoClip, clip_id) if clip_id else None
        assets = s.query(Asset).filter(Asset.job_id == payload["job_id"]).all()
        result = {"event": "result", "status": out["status"], "job": row_to_dict(job),
                  "clip": row_to_dict(clip) if clip else None, "assets": [row_to_dict(a) for a in assets],
                  "storage_root": str(root / "storage")}
    emit(result)
    return result


def main(argv: list[str]) -> int:
    payload = json.loads(Path(argv[1]).read_text())
    result = run_payload(payload)
    return 0 if result["status"] == "done" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
