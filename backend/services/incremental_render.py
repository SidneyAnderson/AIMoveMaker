"""Incremental re-render (owner request, December 7, 2026).

After a full movie is done, change one shot and render again: only shots whose inputs changed are regenerated,
unchanged clips are reused from their existing output assets, and the export is re-assembled.

How a shot is judged stale
--------------------------
shot_inputs() collects everything that changes what the generator would make for a shot: prompt, negative and
structured prompt, RefMods, seed, characters (with each character's keeper LoRA, trigger, strength and portrait),
first/last frame, source and reference assets, the linked keyframe's current selected still, LoRA stack, model,
core operation, duration (end - start, not position), frames, fps, steps, cfg, motion, shifts, edit range,
ControlNet settings, the continuation parent's current output, the shot params (minus bookkeeping keys) and the
project's video family, base variant and canvas. input_hash is the SHA-256 of that dict as canonical JSON.

When a shot renders successfully the worker stores the hash and the dict on the clip (rendered_input_hash,
rendered_inputs) and on the output asset's lineage. A shot is then:
- unrendered: no output asset;
- rendering: a job is running;
- stale: its current hash differs from rendered_input_hash, or it was flagged (continuation parent re-rendered,
  withdrawn size); `reasons` lists the input fields that changed;
- fresh: otherwise. A shot rendered before this feature has no recorded hash and counts as fresh
  (hash_recorded=false) until its next render.

Moving a shot on the timeline, or changing transitions and audio, only needs re-assembly, not regeneration.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import get_settings

# Params keys the app writes after a render; they are results, not inputs.
BOOKKEEPING_PARAMS = {"rendered_seed", "pre_restore_asset_id", "rendered_input_hash"}

_CLIP_FIELDS = (
    "positive_prompt", "negative_prompt", "structured_prompt_json", "refmods_json", "seed", "first_frame_asset_id",
    "last_frame_asset_id", "source_asset_id", "reference_asset_ids", "force_audio_asset_id", "force_audio_mode",
    "lora_stack", "model_id", "core_operation", "frames", "fps", "steps", "cfg_scale", "motion_strength",
    "video_shift", "audio_shift", "edit_in_ms", "edit_out_ms", "continuation_of_clip_id", "overlap_frames",
    "cn_enabled", "cn_type", "cn_control_asset_id", "cn_strength", "cn_start_pct", "cn_end_pct", "rife_enabled",
    "rife_multiplier",
)

# Fields a revert may write back from a version's recorded inputs.
_RESTORABLE = (
    "positive_prompt", "negative_prompt", "structured_prompt_json", "refmods_json", "seed", "first_frame_asset_id",
    "last_frame_asset_id", "source_asset_id", "reference_asset_ids", "lora_stack", "frames", "steps", "cfg_scale",
    "motion_strength", "character_ids",
)


def _character_inputs(session: Session, character_ids: list | None) -> list[dict]:
    from backend.models.character import Character, CharacterLoRA

    out = []
    for cid in character_ids or []:
        ch = session.get(Character, cid)
        if ch is None:
            out.append({"id": cid, "missing": True})
            continue
        keeper = session.execute(select(CharacterLoRA).where(CharacterLoRA.character_id == cid,
                                                             CharacterLoRA.is_keeper.is_(True))).scalars().first()
        out.append({"id": cid, "portrait_asset_id": ch.portrait_asset_id,
                    "keeper": None if keeper is None else {"lora_id": keeper.lora_id, "trigger": keeper.trigger,
                                                          "strength": keeper.strength}})
    return out


def shot_inputs(session: Session, clip) -> dict:
    from backend.models.keyframe import Keyframe
    from backend.models.project import Project
    from backend.models.timeline import Timeline
    from backend.models.track import Track
    from backend.models.video_clip import VideoClip

    data = {f: getattr(clip, f, None) for f in _CLIP_FIELDS}
    data["duration_ms"] = int(clip.end_ms or 0) - int(clip.start_ms or 0)
    data["character_ids"] = list(clip.character_ids or [])
    data["characters"] = _character_inputs(session, clip.character_ids)
    params = {k: v for k, v in (clip.params or {}).items() if k not in BOOKKEEPING_PARAMS}
    data["params"] = params
    kf_id = params.get("keyframe_id")
    kf = session.get(Keyframe, kf_id) if kf_id else None
    data["keyframe_still"] = kf.selected_asset_id if kf is not None else None
    if clip.continuation_of_clip_id:
        parent = session.get(VideoClip, clip.continuation_of_clip_id)
        data["continuation_parent_output"] = parent.output_asset_id if parent is not None else None
    track = session.get(Track, clip.track_id)
    tl = session.get(Timeline, track.timeline_id) if track is not None else None
    project = session.get(Project, tl.project_id) if tl is not None else None
    if project is not None:
        data["project"] = {"core_video_model": project.core_video_model, "h3_base_variant": project.h3_base_variant,
                           "resolution": f"{project.resolution_w}x{project.resolution_h}"}
    return json.loads(json.dumps(data, sort_keys=True, default=str))


def input_hash(inputs: dict) -> str:
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, separators=(",", ":"), default=str)
                          .encode()).hexdigest()


def changed_fields(old: dict | None, new: dict) -> list[str]:
    if not old:
        return []
    keys = set(old) | set(new)
    out = []
    for k in sorted(keys):
        if k == "params":
            po, pn = old.get("params") or {}, new.get("params") or {}
            out += [f"params.{p}" for p in sorted(set(po) | set(pn)) if po.get(p) != pn.get(p)]
        elif old.get(k) != new.get(k):
            out.append(k)
    return out


def shot_status(session: Session, clip) -> dict:
    inputs = shot_inputs(session, clip)
    h = input_hash(inputs)
    reasons: list[str] = []
    if clip.render_state == "rendering":
        state = "rendering"
    elif not clip.output_asset_id:
        state = "unrendered"
    else:
        state = "fresh"
        if clip.rendered_input_hash and clip.rendered_input_hash != h:
            state = "stale"
            reasons = changed_fields(clip.rendered_inputs, inputs) or ["inputs"]
        if clip.stale:
            state, reasons = "stale", [*reasons, "continuation_parent_rerendered"]
        if clip.needs_rerender:
            state, reasons = "stale", [*reasons, "withdrawn_size"]
    return {"clip_id": clip.id, "track_id": clip.track_id, "start_ms": clip.start_ms, "end_ms": clip.end_ms,
            "order": clip.order, "state": state, "reasons": reasons, "input_hash": h,
            "rendered_input_hash": clip.rendered_input_hash, "hash_recorded": bool(clip.rendered_input_hash),
            "output_asset_id": clip.output_asset_id, "keyframe_id": (clip.params or {}).get("keyframe_id")}


def project_clips(session: Session, project_id: str) -> list:
    from backend.models.timeline import Timeline
    from backend.models.track import Track
    from backend.models.video_clip import VideoClip

    tl = session.execute(select(Timeline).where(Timeline.project_id == project_id)).scalars().first()
    if tl is None:
        return []
    tracks = session.execute(select(Track).where(Track.timeline_id == tl.id, Track.type == "video")
                             .order_by(Track.order)).scalars().all()
    ids = [t.id for t in tracks]
    if not ids:
        return []
    order = {t: i for i, t in enumerate(ids)}
    clips = session.execute(select(VideoClip).where(VideoClip.track_id.in_(ids))).scalars().all()
    return sorted(clips, key=lambda c: (order[c.track_id], c.start_ms, c.order))


def project_status(session: Session, project_id: str) -> dict:
    shots = [shot_status(session, c) for c in project_clips(session, project_id)]
    counts: dict[str, int] = {}
    for s in shots:
        counts[s["state"]] = counts.get(s["state"], 0) + 1
    return {"project_id": project_id, "shots": shots, "counts": counts,
            "needs_render": [s["clip_id"] for s in shots if s["state"] in ("stale", "unrendered")]}


# --------------------------------------------------------------------------- worker hooks

def capture_before_render(session: Session, clip) -> dict | None:
    """Called by the worker when it starts a shot render: the inputs this render is made from."""
    try:
        inputs = shot_inputs(session, clip)
        return {"inputs": inputs, "hash": input_hash(inputs), "previous_output": clip.output_asset_id}
    except Exception as exc:  # noqa: BLE001 - bookkeeping must never fail a render
        logger.warning(f"Could not capture shot inputs for clip {clip.id}: {exc}")
        return None


def on_shot_rendered(session: Session, clip, job, assets: list, captured: dict | None, request=None) -> None:
    """Called after a successful shot render: record the hash on the clip and lineage on the new assets."""
    from backend.services.asset_library import record_lineage

    try:
        captured = captured or capture_before_render(session, clip)
        if captured is None:
            return
        out_id = clip.output_asset_id
        for f, asset in assets:
            role = getattr(f, "role", None)
            is_output = asset.id == out_id
            inputs = [{"role": r, "asset_id": captured["inputs"].get(k)} for r, k in (
                ("first_frame", "first_frame_asset_id"), ("last_frame", "last_frame_asset_id"),
                ("source", "source_asset_id"))]
            inputs += [{"role": "reference", "asset_id": a} for a in captured["inputs"].get("reference_asset_ids")
                       or []]
            record_lineage(
                session, asset, job=job, entity_type="videoclip", entity_id=clip.id,
                parent_asset_id=captured.get("previous_output") if is_output else None, inputs=inputs,
                model=(job.route_trace or {}).get("tool_id") if job is not None else None,
                seed=getattr(f, "seed", None), prompt=captured["inputs"].get("positive_prompt"),
                negative_prompt=captured["inputs"].get("negative_prompt"), input_hash=captured["hash"],
                shot_inputs=captured["inputs"] if is_output else None, extra={"role": role},
            )
        if out_id and any(a.id == out_id for _, a in assets):
            clip.rendered_input_hash = captured["hash"]
            clip.rendered_inputs = captured["inputs"]
        session.flush()
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Could not record shot lineage for clip {clip.id}: {exc}")


def revert_shot_to_asset(session: Session, clip, asset, restore_inputs: bool = True) -> None:
    """Put an earlier rendered version back as the shot's output."""
    lineage = asset.lineage or {}
    inputs = lineage.get("shot_inputs")
    if restore_inputs and inputs:
        for f in _RESTORABLE:
            if f in inputs:
                setattr(clip, f, inputs[f])
        params = dict(clip.params or {})
        for k, v in (inputs.get("params") or {}).items():
            params[k] = v
        clip.params = params
    clip.output_asset_id = asset.id
    clip.render_state = "done"
    clip.stale = False
    if inputs:
        clip.rendered_inputs = inputs
        clip.rendered_input_hash = lineage.get("input_hash") or input_hash(inputs)
    session.flush()


def sync_keyframe_still(session: Session, clip) -> bool:
    """A shot linked to a keyframe follows the keyframe's selected still (an inpaint on the keyframe, or a still
    picked from the library) when it re-renders."""
    from backend.models.keyframe import Keyframe

    kf_id = (clip.params or {}).get("keyframe_id")
    kf = session.get(Keyframe, kf_id) if kf_id else None
    if kf is None or not kf.selected_asset_id or kf.selected_asset_id == clip.first_frame_asset_id:
        return False
    old = (clip.rendered_inputs or {})
    # Only follow when the shot's first frame came from the keyframe (or was never set by hand).
    if clip.first_frame_asset_id in (None, old.get("keyframe_still")) or not old:
        clip.first_frame_asset_id = kf.selected_asset_id
        session.flush()
        return True
    return False


# --------------------------------------------------------------------------- plan records

def _plan_path(project_id: str) -> str:
    d = os.path.join(get_settings().STORAGE_BASE_PATH, "rerender")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, f"{project_id}.json")


def write_plan(project_id: str, plan: dict) -> None:
    plan = {**plan, "updated_at": datetime.now(timezone.utc).isoformat()}
    tmp = _plan_path(project_id) + ".tmp"
    with open(tmp, "w") as f:
        json.dump(plan, f, indent=2, default=str)
    os.replace(tmp, _plan_path(project_id))


def read_plan(project_id: str) -> dict | None:
    p = _plan_path(project_id)
    if not os.path.exists(p):
        return None
    with open(p) as f:
        return json.load(f)


TERMINAL = ("done", "failed", "cancelled")


def finalize_plan(session: Session, project_id: str) -> dict:
    """Check a re-render plan: when every shot job is done, queue the re-assembly. Returns the plan."""
    from backend.models.job import Job

    plan = read_plan(project_id)
    if plan is None or plan.get("status") != "rendering_shots":
        return plan or {}
    jobs = {jid: session.get(Job, jid) for jid in plan.get("shot_jobs", {}).values()}
    states = {jid: (j.status if j is not None else "failed") for jid, j in jobs.items()}
    plan["job_states"] = states
    if any(s not in TERMINAL for s in states.values()):
        write_plan(project_id, plan)
        return plan
    failed = [jid for jid, s in states.items() if s != "done"]
    if failed:
        plan["status"] = "failed"
        plan["error"] = f"{len(failed)} shot render(s) did not finish; the export was not re-assembled."
        write_plan(project_id, plan)
        return plan
    from backend.services.finishing_service import UpscaleRefused

    try:
        job = queue_assembly(session, project_id, plan["user_id"], plan.get("render", {}))
    except UpscaleRefused as exc:
        plan["status"], plan["error"] = "failed", exc.message
        write_plan(project_id, plan)
        return plan
    plan["status"], plan["render_job_id"] = "assembling", job.id
    write_plan(project_id, plan)
    return plan


def queue_assembly(session: Session, project_id: str, user_id: str, render: dict):
    """Queue the CPU timeline render (finishing.render_timeline) that re-assembles the export from the clips."""
    from backend import task_dispatch
    from backend.models.job import Job

    params = {"project_id": project_id, "resolution": render.get("resolution", "1920x1080"),
              "fps": int(render.get("fps", 24)), "native_audio_rate": bool(render.get("native_audio_rate", False)),
              "export_format": render.get("export_format", "mp4")}
    task, queue = "finishing.render_timeline", "default"
    if render.get("upscale") == "relayvsr":
        # The re-render asked for RelayVSR (v1.5 B11-09): the same GPU render start_render queues. The request was
        # checked when the re-render started; an upscaler removed since then fails the plan with its reason.
        from backend.models.project import Project
        from backend.services.finishing_service import relayvsr_params

        project = session.get(Project, project_id)
        params.update(relayvsr_params(int(project.resolution_h or 0), params["resolution"]))
        task, queue = "h3.render_timeline_upscaled", "gpu_h3"
    job = Job(user_id=user_id, project_id=project_id, type="render", source_entity_type="project",
              source_entity_id=project_id, celery_queue=queue, priority="normal")
    session.add(job)
    session.flush()
    task_dispatch.dispatch(task, [job.id, params], queue=queue, priority=5)
    return job
