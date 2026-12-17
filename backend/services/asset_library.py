"""Asset library: versions, lineage, thumbnails and reuse of every project file (owner request, December 7, 2026).

Every generated or uploaded file is an Asset row. This module adds what the library needs on top of it:

- version: the n-th file made for the same entity (keyframe, shot or audio clip) and kind; an export counts per
  project. Old versions are never deleted, so a shot can be reverted to an earlier render.
- lineage: which job made it, the job type and operation, the model, seed and prompt, the input assets (source,
  mask, first/last frame, references) and the parent asset (the version it replaced, or the base image of an
  inpaint/outpaint). Assets made before this existed, or by a path that does not record lineage, get a lineage
  rebuilt from their job row the first time the library lists them (marked "reconstructed").
- thumbnails: made on first request (Pillow for images, one ffmpeg frame for video); audio has none.
- reuse: any asset can be put back into the flow (keyframe still, shot first/last frame, shot source, shot output,
  audio clip). The inpaint/outpaint base needs no write: the client sends the asset id as source_asset_id.

The core functions take a sync Session so the Celery workers can call them; the API calls them through
AsyncSession.run_sync.
"""
from __future__ import annotations

import os
import subprocess
from datetime import datetime, timezone

from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.models.asset import Asset

ENTITY_TYPES = ("keyframe", "videoclip", "audioclip", "project", "upload")

# Where an asset can be used, and which asset types fit each slot.
USE_SLOTS = {
    "keyframe_still": ("keyframe", ("image",)),
    "shot_first_frame": ("videoclip", ("image",)),
    "shot_last_frame": ("videoclip", ("image",)),
    "shot_source": ("videoclip", ("image", "video")),
    "shot_output": ("videoclip", ("video",)),
    "shot_reference": ("videoclip", ("image",)),
    "audio_clip": ("audioclip", ("audio",)),
}

# Image job params that name an input asset, and the role the lineage gives it.
_IMAGE_INPUT_KEYS = (
    ("source_asset_id", "base"), ("source_image_asset_id", "base"), ("mask_asset_id", "mask"),
    ("mask_image_asset_id", "mask"), ("cn_control_asset_id", "control"),
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def next_version(session: Session, project_id: str, entity_type: str | None, entity_id: str | None,
                 asset_type: str, exclude_id: str | None = None) -> int:
    q = select(func.count()).select_from(Asset).where(Asset.project_id == project_id, Asset.type == asset_type)
    if entity_type and entity_id:
        q = q.where(Asset.entity_type == entity_type, Asset.entity_id == entity_id)
    else:
        q = q.where(Asset.entity_type == (entity_type or "project"), Asset.entity_id.is_(None))
    if exclude_id:
        q = q.where(Asset.id != exclude_id)
    return int(session.execute(q).scalar() or 0) + 1


def record_lineage(session: Session, asset: Asset, *, job=None, entity_type: str | None = None,
                   entity_id: str | None = None, parent_asset_id: str | None = None,
                   inputs: list[dict] | None = None, model: str | None = None, seed=None, prompt: str | None = None,
                   negative_prompt: str | None = None, input_hash: str | None = None,
                   shot_inputs: dict | None = None, origin: str = "generated", extra: dict | None = None,
                   reconstructed: bool = False) -> Asset:
    """Fill version, parent and lineage on an asset row. Never raises on missing optional data."""
    asset.entity_type = entity_type or asset.entity_type
    asset.entity_id = entity_id or asset.entity_id
    asset.origin = origin or asset.origin or "generated"
    if parent_asset_id and parent_asset_id != asset.id:
        asset.parent_asset_id = parent_asset_id
    if input_hash:
        asset.input_hash = input_hash
    asset.version = next_version(session, asset.project_id, asset.entity_type, asset.entity_id, asset.type,
                                 exclude_id=asset.id)
    lineage = {
        "job_id": getattr(job, "id", None) or asset.job_id,
        "job_type": getattr(job, "type", None),
        "operation": getattr(job, "core_operation", None),
        "model": model,
        "seed": seed,
        "prompt": prompt,
        "negative_prompt": negative_prompt,
        "inputs": [i for i in (inputs or []) if i.get("asset_id")],
        "parent_asset_id": asset.parent_asset_id,
        "input_hash": asset.input_hash,
        "recorded_at": _now_iso(),
    }
    if shot_inputs is not None:
        lineage["shot_inputs"] = shot_inputs
    if extra:
        lineage.update(extra)
    if reconstructed:
        lineage["reconstructed"] = True
    asset.lineage = lineage
    session.flush()
    return asset


def _trace_model(trace: dict | None) -> str | None:
    trace = trace or {}
    for key in ("model_key", "machine_key", "model", "tool_id", "generator"):
        if trace.get(key):
            return str(trace[key])
    return None


def lineage_for_image_job(session: Session, asset_id: str, job_id: str | None, params: dict) -> None:
    """Stills, i2i, inpaint and outpaint (generation_tasks.image_generation_task)."""
    from backend.models.job import Job
    from backend.models.keyframe import Keyframe

    asset = session.get(Asset, asset_id)
    if asset is None:
        return
    job = session.get(Job, job_id) if job_id else None
    inputs = []
    for key, role in _IMAGE_INPUT_KEYS:
        if params.get(key):
            inputs.append({"role": role, "asset_id": params[key]})
    keyframe_id = params.get("keyframe_id") or (job.source_entity_id if job is not None
                                                 and job.source_entity_type == "keyframe" else None)
    parent = next((i["asset_id"] for i in inputs if i["role"] == "base"), None)
    if parent is None and keyframe_id:
        kf = session.get(Keyframe, keyframe_id)
        if kf is not None and kf.selected_asset_id and kf.selected_asset_id != asset_id:
            parent = kf.selected_asset_id
    trace = params.get("route_trace") or (job.route_trace if job is not None else None)
    record_lineage(
        session, asset, job=job, entity_type="keyframe" if keyframe_id else None, entity_id=keyframe_id,
        parent_asset_id=parent, inputs=inputs,
        model=params.get("model_key") or params.get("machine_key") or _trace_model(trace) or params.get("model_id"),
        seed=params.get("seed"), prompt=params.get("positive_prompt") or params.get("prompt"),
        negative_prompt=params.get("negative_prompt"),
        extra={"mode": params.get("mode"), "character_ids": params.get("character_ids") or
               (trace or {}).get("character_ids"), "lora_stack": params.get("lora_stack") or [],
               **({"prompt_expansion": params["prompt_expansion"]} if params.get("prompt_expansion") else {}),
               **({"full_render": params["full_render"]} if params.get("full_render") else {})},
    )


def backfill_lineage(session: Session, asset: Asset) -> None:
    """Rebuild a lineage from the job row for an asset that has none (older files and unhooked paths)."""
    from backend.models.audio_clip import AudioClip
    from backend.models.job import Job
    from backend.models.keyframe import Keyframe
    from backend.models.video_clip import VideoClip

    job = session.get(Job, asset.job_id) if asset.job_id else None
    entity_type = entity_id = prompt = negative = None
    seed = None
    inputs: list[dict] = []
    if job is not None and job.source_entity_type in ("keyframe", "videoclip", "audioclip"):
        entity_type, entity_id = job.source_entity_type, job.source_entity_id
        row = session.get({"keyframe": Keyframe, "videoclip": VideoClip, "audioclip": AudioClip}[entity_type],
                          entity_id)
        if row is not None:
            prompt = getattr(row, "positive_prompt", None) or getattr(row, "prompt", None) \
                or (getattr(row, "params", None) or {}).get("script")  # a VO line's text
            negative = getattr(row, "negative_prompt", None)
            seed = getattr(row, "seed", None)
            for role, attr in (("first_frame", "first_frame_asset_id"), ("last_frame", "last_frame_asset_id"),
                               ("source", "source_asset_id")):
                if getattr(row, attr, None):
                    inputs.append({"role": role, "asset_id": getattr(row, attr)})
    elif asset.subtype == "export" or (job is not None and job.source_entity_type == "project"):
        entity_type = "project"
    elif job is None:
        # A file added straight onto an audio clip (music, SFX, a recorded or imported VO) is a version of it.
        owner = _audio_clip_owning(session, asset)
        if owner is not None:
            entity_type, entity_id = "audioclip", owner.id
            prompt = owner.prompt or (owner.params or {}).get("script")
        else:
            entity_type = "upload"
    trace = job.route_trace if job is not None else None
    record_lineage(session, asset, job=job, entity_type=entity_type, entity_id=entity_id, inputs=inputs,
                   model=_trace_model(trace), seed=(trace or {}).get("seed", seed), prompt=prompt,
                   negative_prompt=negative, origin="uploaded" if job is None else asset.origin,
                   reconstructed=True)


def _audio_clip_owning(session: Session, asset: Asset):
    from backend.models.audio_clip import AudioClip
    from backend.models.timeline import Timeline
    from backend.models.track import Track

    if asset.type != "audio":
        return None
    q = (select(AudioClip).join(Track, AudioClip.track_id == Track.id).join(Timeline, Track.timeline_id == Timeline.id)
         .where(Timeline.project_id == asset.project_id))
    for clip in session.execute(q).scalars():
        if clip.output_asset_id == asset.id or asset.id in ((clip.params or {}).get("takes") or []):
            return clip
    return None


# --------------------------------------------------------------------------- listing and lineage

def asset_usage(session: Session, project_id: str) -> dict[str, list[dict]]:
    """Where each asset is used in the project's flow right now."""
    from backend.models.audio_clip import AudioClip
    from backend.models.keyframe import Keyframe
    from backend.models.storyboard import Storyboard
    from backend.models.timeline import Timeline
    from backend.models.track import Track
    from backend.models.video_clip import VideoClip

    used: dict[str, list[dict]] = {}

    def add(asset_id, kind, entity_id):
        if asset_id:
            used.setdefault(asset_id, []).append({"slot": kind, "entity_id": entity_id})

    sb_ids = [s.id for s in session.execute(select(Storyboard).where(Storyboard.project_id == project_id)).scalars()]
    if sb_ids:
        for kf in session.execute(select(Keyframe).where(Keyframe.storyboard_id.in_(sb_ids))).scalars():
            add(kf.selected_asset_id, "keyframe_still", kf.id)
    tl_ids = [t.id for t in session.execute(select(Timeline).where(Timeline.project_id == project_id)).scalars()]
    track_ids = [t.id for t in session.execute(select(Track).where(Track.timeline_id.in_(tl_ids))).scalars()] \
        if tl_ids else []
    if track_ids:
        for c in session.execute(select(VideoClip).where(VideoClip.track_id.in_(track_ids))).scalars():
            add(c.output_asset_id, "shot_output", c.id)
            add(c.first_frame_asset_id, "shot_first_frame", c.id)
            add(c.last_frame_asset_id, "shot_last_frame", c.id)
            add(c.source_asset_id, "shot_source", c.id)
            for ref in c.reference_asset_ids or []:
                add(ref, "shot_reference", c.id)
        for a in session.execute(select(AudioClip).where(AudioClip.track_id.in_(track_ids))).scalars():
            add(a.output_asset_id, "audio_clip", a.id)
    return used


def list_library(session: Session, project_id: str, *, asset_type: str | None = None, subtype: str | None = None,
                 entity_type: str | None = None, entity_id: str | None = None, q: str | None = None,
                 latest_only: bool = False) -> list[dict]:
    rows = list(session.execute(select(Asset).where(Asset.project_id == project_id)
                                .order_by(Asset.created_at.desc())).scalars())
    for row in rows:
        if row.lineage is None:
            try:
                backfill_lineage(session, row)
            except Exception as exc:  # noqa: BLE001 - a broken old row must not hide the library
                logger.warning(f"Could not rebuild lineage for asset {row.id}: {exc}")
    usage = asset_usage(session, project_id)
    out = []
    seen_entities: set[tuple] = set()
    for row in rows:
        if asset_type and row.type != asset_type:
            continue
        if subtype and row.subtype != subtype:
            continue
        if entity_type and row.entity_type != entity_type:
            continue
        if entity_id and row.entity_id != entity_id:
            continue
        if q:
            hay = " ".join(str(v) for v in (row.label, row.subtype, (row.lineage or {}).get("prompt"),
                                            (row.lineage or {}).get("model"), row.id) if v).lower()
            if q.lower() not in hay:
                continue
        key = (row.entity_type, row.entity_id, row.type)
        if latest_only and row.entity_id:
            if key in seen_entities:
                continue
            seen_entities.add(key)
        out.append(asset_dict(row, usage.get(row.id, [])))
    return out


def asset_dict(row: Asset, used_in: list[dict] | None = None) -> dict:
    lineage = row.lineage or {}
    return {
        "id": row.id, "project_id": row.project_id, "job_id": row.job_id, "type": row.type, "subtype": row.subtype,
        "mime_type": row.mime_type, "width": row.width, "height": row.height, "duration_ms": row.duration_ms,
        "file_size_bytes": row.file_size_bytes, "needs_rerender": bool(row.needs_rerender),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "version": row.version or 1, "parent_asset_id": row.parent_asset_id, "label": row.label,
        "origin": row.origin, "entity_type": row.entity_type, "entity_id": row.entity_id,
        "input_hash": row.input_hash, "lineage": {k: v for k, v in lineage.items() if k != "shot_inputs"},
        "has_shot_inputs": "shot_inputs" in lineage,
        "file_present": bool(row.storage_path) and os.path.exists(row.storage_path),
        "used_in": used_in or [],
        "thumbnail_url": f"/api/projects/{row.project_id}/asset-library/{row.id}/thumbnail"
        if row.type in ("image", "video") else None,
    }


def lineage_chain(session: Session, project_id: str, asset_id: str) -> dict:
    """The asset, its ancestors (parent chain and inputs) and its direct children."""
    asset = session.get(Asset, asset_id)
    if asset is None or asset.project_id != project_id:
        return {}
    ancestors, seen, cur = [], {asset.id}, asset
    while cur is not None and cur.parent_asset_id and cur.parent_asset_id not in seen:
        seen.add(cur.parent_asset_id)
        cur = session.get(Asset, cur.parent_asset_id)
        if cur is not None:
            ancestors.append(asset_dict(cur))
    children = [asset_dict(a) for a in session.execute(
        select(Asset).where(Asset.parent_asset_id == asset.id).order_by(Asset.created_at)).scalars()]
    versions = []
    if asset.entity_id:
        versions = [asset_dict(a) for a in session.execute(
            select(Asset).where(Asset.project_id == project_id, Asset.entity_type == asset.entity_type,
                                Asset.entity_id == asset.entity_id, Asset.type == asset.type)
            .order_by(Asset.version)).scalars()]
    return {"asset": asset_dict(asset), "ancestors": ancestors, "children": children, "versions": versions}


# --------------------------------------------------------------------------- thumbnails

THUMB_EDGE = 320


def thumbnail_path(session: Session, asset: Asset) -> str | None:
    """Make (once) and return a JPEG thumbnail for an image or video asset; None when one cannot be made."""
    if asset.type not in ("image", "video") or not asset.storage_path or not os.path.exists(asset.storage_path):
        return None
    if asset.thumbnail_path and os.path.exists(asset.thumbnail_path):
        return asset.thumbnail_path
    out_dir = os.path.join(get_settings().STORAGE_BASE_PATH, "thumbnails", asset.project_id)
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{asset.id}.jpg")
    try:
        if asset.type == "image":
            from PIL import Image

            with Image.open(asset.storage_path) as im:
                im = im.convert("RGB")
                im.thumbnail((THUMB_EDGE, THUMB_EDGE))
                im.save(out, "JPEG", quality=85)
        else:
            if asset.mime_type == "application/zip":
                return None
            result = subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", asset.storage_path, "-frames:v", "1",
                 "-vf", f"scale={THUMB_EDGE}:-2", out], capture_output=True, timeout=60)
            if result.returncode != 0 or not os.path.exists(out):
                return None
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Thumbnail failed for asset {asset.id}: {exc}")
        return None
    asset.thumbnail_path = out
    session.flush()
    return out


# --------------------------------------------------------------------------- reuse

class UseError(Exception):
    def __init__(self, status: int, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.detail = status, code, message, detail or {}


def _load_target(session: Session, project_id: str, kind: str, target_id: str):
    from backend.models.audio_clip import AudioClip
    from backend.models.keyframe import Keyframe
    from backend.models.storyboard import Storyboard
    from backend.models.timeline import Timeline
    from backend.models.track import Track
    from backend.models.video_clip import VideoClip

    if kind == "keyframe":
        row = session.get(Keyframe, target_id)
        sb = session.get(Storyboard, row.storyboard_id) if row is not None else None
        ok = sb is not None and sb.project_id == project_id
    else:
        row = session.get(VideoClip if kind == "videoclip" else AudioClip, target_id)
        tr = session.get(Track, row.track_id) if row is not None else None
        tl = session.get(Timeline, tr.timeline_id) if tr is not None else None
        ok = tl is not None and tl.project_id == project_id
    if not ok:
        raise UseError(404, "not_found", "That target is not in this project.", {"target_id": target_id})
    return row


def use_asset(session: Session, project_id: str, asset_id: str, slot: str, target_id: str,
              restore_inputs: bool = True) -> dict:
    """Put a library asset into the flow. shot_output is the revert: the shot's output goes back to that version,
    and with restore_inputs its recorded inputs (prompt, seed, characters, frames) come back too, so it is fresh."""
    if slot not in USE_SLOTS:
        raise UseError(422, "invalid_slot", f"Unknown slot {slot!r}.", {"allowed": sorted(USE_SLOTS)})
    kind, types = USE_SLOTS[slot]
    asset = session.get(Asset, asset_id)
    if asset is None or asset.project_id != project_id:
        raise UseError(404, "not_found", "Asset not found in this project.", {"asset_id": asset_id})
    if asset.type not in types:
        raise UseError(422, "asset_type_mismatch", f"A {asset.type} asset cannot be used as {slot}.",
                       {"asset_type": asset.type, "allowed": list(types)})
    row = _load_target(session, project_id, kind, target_id)
    if slot == "keyframe_still":
        row.selected_asset_id = asset.id
        cands = list(row.candidate_asset_ids or [])
        if asset.id not in cands:
            row.candidate_asset_ids = [*cands, asset.id]
    elif slot == "shot_first_frame":
        row.first_frame_asset_id = asset.id
    elif slot == "shot_last_frame":
        row.last_frame_asset_id = asset.id
    elif slot == "shot_source":
        row.source_asset_id = asset.id
    elif slot == "shot_reference":
        refs = list(row.reference_asset_ids or [])
        if asset.id not in refs:
            row.reference_asset_ids = [*refs, asset.id]
    elif slot == "shot_output":
        from backend.services.incremental_render import revert_shot_to_asset

        revert_shot_to_asset(session, row, asset, restore_inputs=restore_inputs)
    elif slot == "audio_clip":
        row.output_asset_id = asset.id
        row.render_state = "done"
    session.flush()
    return {"slot": slot, "target_id": target_id, "asset_id": asset.id}


def record_upload(session: Session, asset: Asset) -> None:
    record_lineage(session, asset, entity_type="upload", origin="uploaded",
                   extra={"original_mime_type": asset.mime_type})
