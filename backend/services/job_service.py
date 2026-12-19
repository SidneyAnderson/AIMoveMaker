"""Job and batch service — CRUD, dispatch, VRAM gating."""
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.batch import Batch
from backend.models.job import Job
from backend.models.model_registry import ModelRegistry


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

async def list_jobs(
    db: AsyncSession,
    project_id: str | None = None,
    status_filter: str | None = None,
    type_filter: str | None = None,
    skip: int = 0,
    limit: int = 100,
) -> tuple[list[Job], int]:
    q = select(Job)
    cq = select(func.count()).select_from(Job)

    if project_id:
        q = q.where(Job.project_id == project_id)
        cq = cq.where(Job.project_id == project_id)
    if status_filter:
        q = q.where(Job.status == status_filter)
        cq = cq.where(Job.status == status_filter)
    if type_filter:
        q = q.where(Job.type == type_filter)
        cq = cq.where(Job.type == type_filter)

    total = (await db.execute(cq)).scalar() or 0
    result = await db.execute(
        q.order_by(Job.queued_at.desc()).offset(skip).limit(limit)
    )
    return list(result.scalars().all()), total


# Job types that run on the project's video family (v1.4 GEN-01, A11.2).
VIDEO_JOB_TYPES = {"video_generation", "video_preview", "video_continuation", "latent_upscale", "video_upscale"}


async def _sync_linked_still(db: AsyncSession, clip) -> None:
    """A shot linked to a keyframe starts from that keyframe's selected still. The script importer links shots
    before any still exists, so a shot rendered after the still was picked had no first frame and ran
    text-to-video (NaughtyList run, December 7, 2026). Fill an empty first frame from the linked keyframe; a first
    frame the user set on the shot is left alone (re-render keeps them in sync after that)."""
    from backend.models.keyframe import Keyframe

    if clip.first_frame_asset_id:
        return
    keyframe_id = (clip.params or {}).get("keyframe_id")
    keyframe = await db.get(Keyframe, keyframe_id) if keyframe_id else None
    if keyframe is not None and keyframe.selected_asset_id:
        clip.first_frame_asset_id = keyframe.selected_asset_id
        await db.flush()


async def _create_family_video_job(db: AsyncSession, user_id: str, data: dict) -> Job:
    """Route a video job through the project's family adapter (v1.4 A19; v1.5 B4, B7).

    The project must be assigned (409 core_model_required, v1.5 B2-04). The adapter plans the internal route from the
    clip's core_operation; the job records celery_queue, core_operation and route_trace, and is sent to the family's
    GPU queue. It is never sent to the v1 LTX/WAN task (v1.5 B1-06).
    """
    from dataclasses import asdict

    from backend.api_errors import raise_api_error
    from backend.core_video import FAMILY_QUEUE
    from backend.models.project import Project
    from backend.models.video_clip import VideoClip
    from backend.services.project_service import require_core_model_assigned
    from backend.services.routing_service import plan_for_clip

    project = await db.get(Project, data["project_id"])
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    require_core_model_assigned(project)
    if data.get("source_entity_type") != "videoclip":
        raise_api_error(422, "source_asset_required", "Video jobs must reference a video clip.")
    clip = await db.get(VideoClip, data["source_entity_id"])
    if clip is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Video clip not found")

    # Phase 3: a run may override the clip's operation (reroll-upscale runs restore_refine on the clip's output).
    # v1.6 C13-01: the three-seed preview is gone. video_preview is refused.
    if data.get("type") == "video_preview":
        raise_api_error(status.HTTP_409_CONFLICT, "capability_unavailable",
                        "The three-seed H3 preview was removed. Render the shot at the project canvas.")
    override = data.pop("operation_override", None)
    extra = data.pop("options", None) or {}
    await _sync_linked_still(db, clip)
    if clip.character_ids:
        from backend.services.character_service import characters_for_ids

        extra["characters"] = await characters_for_ids(db, list(clip.character_ids))
        extra.setdefault("approved_still_asset_id", clip.first_frame_asset_id)
    operation, request, trace = plan_for_clip(project, clip, operation_override=override, extra_options=extra)
    overrides = {k: extra.pop(k) for k in ("seed", "frames", "width", "height", "steps") if extra.get(k) is not None}
    request.options.pop("previews", None)
    for key, value in overrides.items():  # A9.6 bodies: seed, frames, size
        setattr(request, key, value)
        request.options.pop(key, None)
    from backend.resolutions import size_allowed

    if request.width and request.height and not size_allowed("minimax_h3", request.width, request.height):
        from backend.resolutions import allowed_labels

        raise_api_error(422, "resolution_not_supported",
                        f"H3 does not render at {request.width}x{request.height}.",
                        {"width": request.width, "height": request.height, "allowed": allowed_labels("minimax_h3")})

    from backend.config import get_settings as _settings
    from backend.h3_prompt import weighted_refmods

    if weighted_refmods(clip.refmods_json) and not _settings().H3_REFMODS_AVAILABLE:  # Note N2-02, v1.4 R6
        raise_api_error(status.HTTP_409_CONFLICT, "capability_unavailable",
                        "Weighted RefMods need the H3 RefMods port, which is not available yet. Set the weights "
                        "to 1.0 to use them as plain references.",
                        {"refmods": [m.get("slot") for m in weighted_refmods(clip.refmods_json)]})

    from backend.services.preflight_service import preflight_clip

    pre = await preflight_clip(db, project, clip)  # LIB-06: no GPU job when a piece is missing
    if any(p.get("reason") == "license_authorization_required" for p in pre["missing_pieces"]):
        raise_api_error(status.HTTP_403_FORBIDDEN, "license_authorization_required",
                        "MiniMax H3 needs a recorded license authorization for this deployment before generating.")
    if not pre["ok"]:
        raise_api_error(status.HTTP_409_CONFLICT, "missing_model_piece",
                        "Required model pieces are missing for this operation.",
                        {"missing_pieces": pre["missing_pieces"]})
    if pre["vram_estimate_mb"]:
        data["vram_estimate_mb"] = pre["vram_estimate_mb"]
    offer_id = data.pop("vastai_offer_id", None)
    if data.get("gpu_target") == "vastai":  # v1 6.4: never dispatched to the cloud without the user's confirmation
        if not data.get("user_ack"):
            raise_api_error(422, "vastai_ack_required", "Confirm the Vast.ai offer and its cost before sending.")
        if not offer_id:
            raise_api_error(422, "vastai_ack_required", "Choose one of the Vast.ai offers to send the job to.")
        from datetime import datetime as _dt, timezone as _tz

        from backend import secrets_store
        from backend.config import get_settings as _gs

        key, _ = secrets_store.resolve("VASTAI_API_KEY", None)
        if not key or not _gs().VASTAI_SSH_KEY_PATH:
            raise_api_error(status.HTTP_409_CONFLICT, "vastai_not_configured",
                            "Vast.ai needs the Admin's API key and SSH key path before jobs can burst.")
        data["user_ack_at"] = _dt.now(_tz.utc)
    data.update(celery_queue=FAMILY_QUEUE[project.core_video_model], core_operation=operation.value,
                route_trace=trace.to_dict())
    job = Job(user_id=user_id, **data)
    db.add(job)
    await db.flush()
    clip.job_id = job.id
    await db.flush()

    from backend import task_dispatch

    priority = {"high": 9, "medium": 7, "normal": 5, "low": 2}.get(job.priority, 5)
    # 503 redis_unavailable when the queue is down; the transaction then rolls back (A4.6).
    if job.gpu_target == "vastai":
        job.celery_queue = "default"  # the local GPU is not used; the instance runs the job
        task_dispatch.dispatch("vastai.run_core_operation",
                               [job.id, project.core_video_model, operation.value, asdict(request), offer_id],
                               queue="default", priority=priority)
        return job
    task_dispatch.dispatch("h3.run_core_operation",
                           [job.id, project.core_video_model, operation.value, asdict(request)],
                           queue=job.celery_queue, priority=priority)
    return job


IMAGE_JOB_TYPES = {"image_generation", "inpaint", "outpaint"}
EDIT_JOB_TYPES = {"inpaint", "outpaint"}
# Audit item 5: the edit inputs a client may pass in JobCreate.params; they reach the image worker unchanged.
EDIT_PARAM_KEYS = ("source_asset_id", "mask_asset_id", "positive_prompt", "negative_prompt", "denoise_strength",
                   "expand_direction", "expand_amount", "seed")
EXPAND_DIRECTIONS = ("left", "right", "up", "down", "all")
EXPAND_ALIASES = {"top": "up", "bottom": "down"}  # the canvas editor's words
EXPAND_AMOUNT_RANGE = (16, 1024)  # the pipeline also refuses a margin that would shrink the still below half


def keeper_lora_entry(lora: dict) -> dict:
    """A character's keeper FLUX LoRA as a job lora_stack entry, at the character's own strength."""
    weight = float(lora.get("strength") if lora.get("strength") is not None else 1.0)
    return {"name": lora.get("name"), "storage_path": lora.get("storage_path") or "", "lora_id": lora.get("lora_id"),
            "weight": weight, "clip_weight": weight, "trigger": lora.get("trigger") or ""}


def with_triggers(prompt: str, lora_stack: list[dict]) -> str:
    """The prompt led by every stack trigger it does not already contain, so the LoRA fires."""
    missing = [t for t in (e.get("trigger") for e in lora_stack or []) if t and t not in (prompt or "")]
    return ", ".join(missing + [prompt]) if missing and prompt else (", ".join(missing) or prompt)


def _edit_params(job_type: str | None, params: dict | None) -> dict:
    """Validate and keep the edit inputs of an inpaint / outpaint job. 422 when a required one is missing."""
    from backend.api_errors import raise_api_error

    if job_type not in EDIT_JOB_TYPES:
        return {}
    params = {k: v for k, v in (params or {}).items() if k in EDIT_PARAM_KEYS and v is not None}
    if not params.get("source_asset_id"):
        raise_api_error(422, "source_asset_required", f"An {job_type} job needs params.source_asset_id (the still).")
    if job_type == "inpaint" and not params.get("mask_asset_id"):
        raise_api_error(422, "mask_required", "An inpaint job needs params.mask_asset_id (white = area to redraw).")
    if job_type == "outpaint":
        direction = params.get("expand_direction", "up")
        direction = EXPAND_ALIASES.get(direction, direction)
        if direction not in EXPAND_DIRECTIONS:
            raise_api_error(422, "invalid_expand_direction", f"expand_direction must be one of {list(EXPAND_DIRECTIONS)}.")
        params["expand_direction"] = direction
        amount = int(params.get("expand_amount") or 192)
        lo, hi = EXPAND_AMOUNT_RANGE
        if not lo <= amount <= hi:
            raise_api_error(422, "invalid_expand_amount", f"expand_amount is {lo} to {hi} px of new picture.")
        params["expand_amount"] = amount
    params["mode"] = job_type
    return params
# Image jobs run in the gpu_h3 worker: it is the venv on the pinned diffusers 0.43.0 with peft (v1.4 IMG-13).
# The app venv's diffusers 0.33 has no Z-Image, Krea 2, FLUX 3 Klein or MiniMax-H3-Image pipelines and no peft,
# so a FLUX character LoRA could not load there (found in the December 6, 2026 GPU test run).
IMAGE_JOB_QUEUE = "gpu_h3"

# Per-model sampling defaults for a keyframe still (vendor examples; FLUX per v1.6 C9).
IMAGE_MODEL_DEFAULTS = {
    "flux1_dev": {"steps": 28, "cfg_scale": 3.5},
    "z_image_turbo": {"steps": 8, "cfg_scale": 0.0},
    "krea_2_turbo": {"steps": 8, "cfg_scale": 0.0},
    "flux_3_image_klein": {"steps": 16, "cfg_scale": 1.0},
    "minimax_h3_image": {"steps": 6, "cfg_scale": 1.0},
}


def keyframe_exec_params(keyframe, model, *, prompt: str, width: int, height: int, route_trace: dict | None,
                         lora_stack: list[dict] | None = None, seeds: list[int] | None = None,
                         variation_count: int | None = None, mode: str = "t2i") -> dict:
    """What the image worker needs to run a keyframe still. Not stored on the Job row (no such columns)."""
    key = getattr(model, "machine_key", None) or ""
    defaults = IMAGE_MODEL_DEFAULTS.get(key, {})
    params = dict(keyframe.params or {})
    seed = seeds[0] if seeds else keyframe.seed
    return {
        "model_path": getattr(model, "storage_path", None) or "",
        "machine_key": key,
        "mode": mode,
        "positive_prompt": prompt,
        "negative_prompt": "" if key in IMAGE_MODEL_DEFAULTS else (keyframe.negative_prompt or ""),
        "width": int(width),
        "height": int(height),
        "steps": int(params.get("steps") or defaults.get("steps") or 30),
        "cfg_scale": float(params.get("guidance") if params.get("guidance") is not None
                           else defaults.get("cfg_scale", 7.0)),
        "seed": seed if seed is not None else -1,
        "seed_mode": "variation" if seeds else (keyframe.seed_mode or "random"),
        "variation_count": int(variation_count or keyframe.variation_count or 1),
        "lora_stack": list(lora_stack or []),
        "route_trace": route_trace or {},
        # MiniMax-H3-Image prompt expansion (December 15, 2026): on unless the keyframe turned it off.
        "expand_prompt": params.get("expand_prompt") is not False,
    }


async def _prepare_image_job(db: AsyncSession, data: dict, width: int | None, height: int | None) -> None:
    """Enforce the image-model whitelist and, for a named character, plan the FLUX still (v1.6 C3, C6, C9)."""
    from backend.api_errors import raise_api_error
    from backend.models.keyframe import Keyframe
    from backend.models.model_registry import ModelRegistry
    from backend.models.project import Project
    from backend.resolutions import resolve_requested_size
    from backend.services.character_service import characters_for_ids
    from backend.still_routing import (FLUX_KEY, StackLimit, keeper_flux_lora, plan_flux_character_still,
                                       plan_plate_or_edit)

    if data.get("source_entity_type") != "keyframe":
        return
    keyframe = await db.get(Keyframe, data.get("source_entity_id"))
    if keyframe is None:
        return
    project = await db.get(Project, data["project_id"]) if data.get("project_id") else None
    params = dict(keyframe.params or {})
    width = width if width is not None else params.get("width")
    height = height if height is not None else params.get("height")
    characters = await characters_for_ids(db, list(keyframe.character_ids or []))
    canvas_w = project.resolution_w if project else 1344
    canvas_h = project.resolution_h if project else 768
    # C5-05: an item edit is Klein, even when the still was made with a character LoRA.
    if data.pop("skip_character_still", False):
        return
    is_edit_job = data.get("type") in EDIT_JOB_TYPES  # an inpaint / outpaint redraws a region on the keyframe model
    if any(keeper_flux_lora(c) for c in characters) and not is_edit_job:
        from backend.image_registry import _row, explicit_image_ok

        flux = await _row(db, FLUX_KEY)
        if not explicit_image_ok(flux):
            raise_api_error(409, "image_default_unavailable",
                            "This character needs FLUX.1 Dev, and that model is not active with its license recorded.")
        if width and height:
            requested = resolve_requested_size(FLUX_KEY, int(width), int(height), canvas_w, canvas_h)
            if requested.get("error"):
                raise_api_error(422, "resolution_not_supported",
                                f"flux1_dev does not render at {width}x{height}.",
                                {"width": int(width), "height": int(height), "allowed": requested["allowed"],
                                 "model": FLUX_KEY})
        try:
            plan = plan_flux_character_still(
                characters, canvas_w=canvas_w, canvas_h=canvas_h,
                prompt=keyframe.positive_prompt or "",
                allow_stack=bool(params.get("allow_lora_stack")),
                candidates=keyframe.variation_count or None)
        except StackLimit as exc:
            raise_api_error(422, exc.error_code, exc.message)
        if flux is not None and not flux.fits_target_vram:
            plan["route_trace"].setdefault("warnings", []).append("profile_unverified")
        data["route_trace"] = plan["route_trace"]
        keyframe.route_trace = plan["route_trace"]
        keyframe.params = {**params, "width": plan["width"], "height": plan["height"],
                           "steps": plan["steps"], "guidance": plan["guidance"], "cfg": plan["cfg"],
                           "resize": plan.get("resize")}
        data["_exec"] = keyframe_exec_params(
            keyframe, flux, prompt=plan["prompt"], width=plan["width"], height=plan["height"],
            route_trace=plan["route_trace"], lora_stack=plan["lora_stack"], seeds=plan["seeds"],
            variation_count=plan["variation_count"])
        return
    if not keyframe.model_id and project is not None and not is_edit_job:
        # A keyframe made without a model pick (e.g. by the script importer) uses the live C15 T2I default, the same
        # model the storyboard gives a new keyframe. Without this the worker got no model path. When no default is
        # enabled the job keeps the old behaviour (no model path) rather than failing here.
        from fastapi import HTTPException

        from backend.image_registry import resolve_image_default

        try:
            keyframe.model_id = (await resolve_image_default(db, project)).id
        except HTTPException:
            pass
    if keyframe.model_id and project is not None:
        model = await db.get(ModelRegistry, keyframe.model_id)
        key = model.machine_key if model and model.machine_key else ""
        if not key:
            return
        if not (width and height):
            width, height = canvas_w, canvas_h  # C6-05: the project canvas, mapped to the model's whitelist
        if params.get("mode") == "edit" or keyframe.mode in ("i2i", "inpaint"):
            try:
                plate = plan_plate_or_edit(is_edit=True, canvas_w=canvas_w, canvas_h=canvas_h, machine_key=key)
                data["route_trace"] = plate["route_trace"]
            except StackLimit:
                pass
        resolved = resolve_requested_size(key, int(width), int(height), canvas_w, canvas_h)
        if resolved.get("error"):
            raise_api_error(422, "resolution_not_supported",
                            f"{key} does not render at {width}x{height}.",
                            {"width": int(width), "height": int(height), "allowed": resolved["allowed"],
                             "model": key})
        data["route_trace"] = {"model": key, "width": resolved["generate_width"],
                               "height": resolved["generate_height"], "resize": resolved.get("resize")}
        keyframe.route_trace = data["route_trace"]
        if data.get("type") in IMAGE_JOB_TYPES:
            stack = list(keyframe.lora_stack or [])
            if is_edit_job and key == FLUX_KEY:
                # An inpaint or outpaint of a character's FLUX still paints with that character's keeper LoRA, so a
                # face or body it adds is the character (December 19, 2026). One result, not the keyframe's count.
                have = {e.get("lora_id") for e in stack}
                stack += [keeper_lora_entry(lora) for lora in (keeper_flux_lora(c) for c in characters)
                          if lora and lora.get("lora_id") not in have]
                data["route_trace"] = {**data["route_trace"], "character_loras": [e["name"] for e in stack]}
                keyframe.route_trace = data["route_trace"]
            data["_exec"] = keyframe_exec_params(
                keyframe, model, prompt=keyframe.positive_prompt or "", width=resolved["generate_width"],
                height=resolved["generate_height"], route_trace=data["route_trace"], lora_stack=stack,
                variation_count=1 if is_edit_job else None, mode=data["type"] if is_edit_job else "t2i")


async def start_item_edit(db: AsyncSession, user_id: str, project_id: str, keyframe_id: str, body: dict) -> dict:
    """Queue a Klein item edit (v1.6 C5-05). Does not load character LoRAs or start the face detail pass."""
    from backend.api_errors import raise_api_error
    from backend.image_registry import _row, check_explicit_image_model
    from backend.klein_edit import plan_klein_item_edit
    from backend.models.keyframe import Keyframe
    from backend.models.project import Project
    from backend.models.storyboard import Storyboard
    from backend.services.character_service import characters_for_ids
    from backend.still_routing import KLEIN_KEY, StackLimit

    keyframe = await db.get(Keyframe, keyframe_id)
    if keyframe is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Keyframe not found")
    storyboard = await db.get(Storyboard, keyframe.storyboard_id)
    if storyboard is None or storyboard.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Keyframe not found")
    source_id = body.get("source_asset_id") or keyframe.selected_asset_id
    if not source_id:
        raise_api_error(422, "source_asset_required",
                        "An item edit needs the still to edit. Select a keyframe image first.")
    project = await db.get(Project, project_id)
    klein = await _row(db, KLEIN_KEY)
    if klein is None:
        raise_api_error(409, "image_default_unavailable",
                        "Item edits use FLUX 3 Image Klein, and that model is not registered.")
    await check_explicit_image_model(db, klein.id)
    characters = await characters_for_ids(db, list(keyframe.character_ids or []))
    try:
        plan = plan_klein_item_edit(
            prompt=body["prompt"], canvas_w=project.resolution_w, canvas_h=project.resolution_h,
            source_asset_id=source_id, character_names=[c["name"] for c in characters],
            protect_faces=body.get("protect_faces", True), face_boxes=body.get("face_boxes"))
    except StackLimit as exc:
        raise_api_error(422, exc.error_code, exc.message)
    keyframe.route_trace = plan["route_trace"]
    job = await create_job(db, user_id, {
        "project_id": project_id, "type": "inpaint", "source_entity_type": "keyframe",
        "source_entity_id": keyframe.id, "model_id": klein.id,
        "route_trace": plan["route_trace"], "skip_character_still": True,
        "_exec": {"steps": IMAGE_MODEL_DEFAULTS["flux_3_image_klein"]["steps"], "seed": body.get("seed", 42),
                  "seed_mode": "fixed", "positive_prompt": body["prompt"], "machine_key": KLEIN_KEY},
    })
    trace = plan["route_trace"]
    return {
        "job_id": job.id,
        "status": job.status,
        "operation": "item_edit",
        "model": "FLUX 3 Image Klein",
        "protect_faces": trace["protect_faces"],
        "character_loras_loaded": False,
        "face_detail_pass": False,
        "generate_width": trace["width"],
        "generate_height": trace["height"],
        "resize": trace["resize"],
        "likeness_checks": trace["likeness_checks"],
        "auto_accept": None,
        "show_both_versions": False,
        "versions": trace["versions"],
        "route_trace": trace,
    }


async def start_face_pass(db: AsyncSession, user_id: str, project_id: str, keyframe_id: str, body: dict) -> dict:
    """Queue a face detail pass (v1.6 C5, route B): FLUX.1 Dev inpaint of one face box with the keeper LoRA."""
    from backend.api_errors import raise_api_error
    from backend.face_detail import (FACE_CROP_SIZE, FACE_PASS_MARGIN, INPAINT_GUIDANCE, INPAINT_STEPS,
                                     FacePassError, plan_face_detail, validate_face_box)
    from backend.image_registry import _row, check_explicit_image_model
    from backend.models.asset import Asset
    from backend.models.keyframe import Keyframe
    from backend.models.storyboard import Storyboard
    from backend.services.character_service import characters_for_ids
    from backend.still_routing import FLUX_KEY, keeper_flux_lora

    keyframe = await db.get(Keyframe, keyframe_id)
    storyboard = await db.get(Storyboard, keyframe.storyboard_id) if keyframe is not None else None
    if keyframe is None or storyboard is None or storyboard.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Keyframe not found")
    source_id = body.get("source_asset_id") or keyframe.selected_asset_id
    source = await db.get(Asset, source_id) if source_id else None
    if source is None or source.project_id != project_id:
        raise_api_error(422, "source_asset_required", "A face pass needs the still to edit. Select a keyframe image first.")
    characters = await characters_for_ids(db, [body.get("character_id")])
    if not characters:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Character not found")
    character = characters[0]
    lora = keeper_flux_lora(character)
    route = body.get("route")
    portrait = await db.get(Asset, character["portrait_asset_id"]) if character.get("portrait_asset_id") else None
    try:
        plan = plan_face_detail(has_flux_keeper=lora is not None, route=route, has_portrait=portrait is not None)
        size = (source.width, source.height)
        if not all(size):
            try:
                from PIL import Image

                with Image.open(source.storage_path) as im:
                    size = im.size
            except Exception:  # noqa: BLE001 - the worker clamps the crop to the still
                size = (None, None)
        box = validate_face_box(body.get("face_box"), *size)
    except FacePassError as exc:
        raise_api_error(422, exc.error_code, exc.message)
    if plan["route"] == "H":
        return await _start_h3_image_face_pass(db, user_id, project_id, keyframe, source, character, portrait,
                                               plan, box, size, body)
    strength = float(body["strength"]) if body.get("strength") is not None else plan["strength"]
    if not plan["strength_min"] <= strength <= plan["strength_max"]:
        raise_api_error(422, "strength_out_of_range",
                        f"Face pass strength is {plan['strength_min']} to {plan['strength_max']}.")
    flux = await _row(db, FLUX_KEY)
    if flux is None:
        raise_api_error(409, "image_default_unavailable", "The face pass uses FLUX.1 Dev, and it is not registered.")
    await check_explicit_image_model(db, flux.id)
    trigger = lora.get("trigger") or ""
    prompt = (body.get("prompt") or "").strip() or \
        "a detailed, natural, photorealistic face with the same expression, head angle and lighting"
    full_prompt = f"{trigger}, {prompt}" if trigger else prompt
    seed = int(body["seed"]) if body.get("seed") is not None else int(lora.get("seed") or 42)
    weight = float(lora.get("strength") if lora.get("strength") is not None else 1.0)
    stack = [{"name": lora.get("name"), "storage_path": lora.get("storage_path") or "", "lora_id": lora.get("lora_id"),
              "weight": weight, "clip_weight": weight, "trigger": trigger}]
    trace = {
        "operation": "face_pass", "route": plan["route"], "model": FLUX_KEY, "pipeline": plan["pipeline"],
        "character": character.get("name"), "character_id": character.get("id"), "lora": lora.get("name"),
        "trigger": trigger, "face_box": list(box), "margin": FACE_PASS_MARGIN, "crop_size": list(FACE_CROP_SIZE),
        "strength": strength, "steps": INPAINT_STEPS, "guidance": INPAINT_GUIDANCE, "seed": seed,
        "source_asset_id": source.id, "prompt": full_prompt, "likeness_measured": False,
    }
    keyframe.route_trace = trace
    job = await create_job(db, user_id, {
        "project_id": project_id, "type": "inpaint", "source_entity_type": "keyframe",
        "source_entity_id": keyframe.id, "model_id": flux.id, "route_trace": trace, "skip_character_still": True,
        "_exec": {"model_path": flux.storage_path, "machine_key": FLUX_KEY, "mode": "inpaint",
                  "positive_prompt": full_prompt, "negative_prompt": "", "steps": INPAINT_STEPS,
                  "cfg_scale": INPAINT_GUIDANCE, "seed": seed, "seed_mode": "fixed", "variation_count": 1,
                  "lora_stack": stack, "route_trace": trace, "source_asset_id": source.id, "face_box": list(box),
                  "denoise_strength": strength, "width": size[0], "height": size[1]},
    })
    return {"job_id": job.id, "status": job.status, "operation": "face_pass", "character": character.get("name"),
            "lora": lora.get("name"), "trigger": trigger, "strength": strength, "face_box": list(box),
            "seed": seed, "route_trace": trace}


async def start_character_composite(db: AsyncSession, user_id: str, project_id: str, keyframe_id: str,
                                    body: dict) -> dict:
    """Queue a character composite (backend/character_composite.py): the character rendered alone with their keeper
    LoRA, cut out with SAM 3.1 and placed into `person_box` of the keyframe's still, edges blended with the LoRA."""
    from pathlib import Path

    from backend import character_composite as cc
    from backend.api_errors import raise_api_error
    from backend.audio_registry import SEGMENTER_KEY
    from backend.face_detail import INPAINT_GUIDANCE, INPAINT_STEPS
    from backend.image_registry import _row, check_explicit_image_model
    from backend.models.asset import Asset
    from backend.models.keyframe import Keyframe
    from backend.models.storyboard import Storyboard
    from backend.services.character_service import characters_for_ids
    from backend.still_routing import FLUX_KEY, keeper_flux_lora

    keyframe = await db.get(Keyframe, keyframe_id)
    storyboard = await db.get(Storyboard, keyframe.storyboard_id) if keyframe is not None else None
    if keyframe is None or storyboard is None or storyboard.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Keyframe not found")
    source_id = body.get("source_asset_id") or keyframe.selected_asset_id
    source = await db.get(Asset, source_id) if source_id else None
    if source is None or source.project_id != project_id:
        raise_api_error(422, "source_asset_required",
                        "A character composite needs the still to put the character into. Select a keyframe image first.")
    characters = await characters_for_ids(db, [body.get("character_id")])
    if not characters:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Character not found")
    character = characters[0]
    lora = keeper_flux_lora(character)
    if lora is None:
        raise_api_error(422, "lora_load_failed",
                        "A character composite renders the character with their keeper FLUX LoRA, and this "
                        "character has none.")
    prompt = (body.get("prompt") or "").strip()
    if not prompt:
        raise_api_error(422, "prompt_required", "Describe the person's pose, framing, wardrobe and light.")
    size = (source.width, source.height)
    if not all(size):
        try:
            from PIL import Image

            with Image.open(source.storage_path) as im:
                size = im.size
        except Exception:  # noqa: BLE001 - the worker clamps to the still
            size = (None, None)
    try:
        box = cc.validate_person_box(body.get("person_box"), *size)
        remove_boxes = cc.validate_remove_boxes(body.get("remove_boxes"), *size)
    except cc.CompositeError as exc:
        raise_api_error(422, exc.error_code, exc.message)
    strength = float(body["blend_strength"]) if body.get("blend_strength") is not None else cc.BLEND_STRENGTH_DEFAULT
    lo, hi = cc.BLEND_STRENGTH_RANGE
    if not lo <= strength <= hi:
        raise_api_error(422, "strength_out_of_range", f"Blend strength is {lo} to {hi}.")
    colour = float(body["colour_match"]) if body.get("colour_match") is not None else cc.COLOUR_MATCH_DEFAULT
    if not 0.0 <= colour <= 1.0:
        raise_api_error(422, "strength_out_of_range", "Colour match is 0 to 1.")
    flux = await _row(db, FLUX_KEY)
    if flux is None:
        raise_api_error(409, "image_default_unavailable", "The composite uses FLUX.1 Dev, and it is not registered.")
    await check_explicit_image_model(db, flux.id)
    sam = (await db.execute(select(ModelRegistry).where(ModelRegistry.machine_key == SEGMENTER_KEY))).scalar_one_or_none()
    if sam is None or not sam.is_active or not sam.storage_path or not Path(sam.storage_path).exists():
        raise_api_error(409, "missing_model_piece", "The composite cuts the person out with SAM 3.1, and it is not "
                        "registered and active.")
    trigger = lora.get("trigger") or ""
    seed = int(body["seed"]) if body.get("seed") is not None else int(lora.get("seed") or 42)
    weight = float(lora.get("strength") if lora.get("strength") is not None else 1.0)
    stack = [{"name": lora.get("name"), "storage_path": lora.get("storage_path") or "", "lora_id": lora.get("lora_id"),
              "weight": weight, "clip_weight": weight, "trigger": trigger}]
    solo_size = cc.solo_size_for(box[2], box[3])
    remove_existing = bool(body.get("remove_existing", True))
    if remove_boxes and not remove_existing:
        raise_api_error(422, "remove_boxes_invalid", "remove_boxes paint out parts of the old person, so they need "
                        "remove_existing.")
    flip = bool(body.get("flip", False))
    background = (body.get("background") or "").strip()
    plate_prompt = (f"{background.rstrip('.')}. Nobody standing there. Real photograph." if background
                    else cc.PLATE_PROMPT)
    composite = {"person_box": list(box), "solo_size": list(solo_size), "solo_prompt": cc.solo_prompt(trigger, prompt),
                 "blend_prompt": cc.blend_prompt(trigger, prompt), "blend_strength": strength,
                 "colour_match": colour, "remove_existing": remove_existing,
                 "remove_boxes": [list(b) for b in remove_boxes], "flip": flip, "plate_prompt": plate_prompt, "band_px": cc.BAND_PX_DEFAULT, "sam_dir": sam.storage_path}
    trace = {
        "operation": "character_composite", "model": FLUX_KEY, "segmenter": SEGMENTER_KEY,
        "character": character.get("name"), "character_id": character.get("id"), "lora": lora.get("name"),
        "trigger": trigger, "person_box": list(box), "solo_size": list(solo_size), "blend_strength": strength,
        "colour_match": colour, "remove_existing": remove_existing, "remove_boxes": [list(b) for b in remove_boxes],
        "flip": flip, "steps": INPAINT_STEPS,
        "guidance": INPAINT_GUIDANCE, "seed": seed, "source_asset_id": source.id, "prompt": prompt,
        "likeness_measured": False,
    }
    keyframe.route_trace = trace
    job = await create_job(db, user_id, {
        "project_id": project_id, "type": "inpaint", "source_entity_type": "keyframe",
        "source_entity_id": keyframe.id, "model_id": flux.id, "route_trace": trace, "skip_character_still": True,
        "_exec": {"model_path": flux.storage_path, "machine_key": FLUX_KEY, "mode": "inpaint",
                  "positive_prompt": composite["blend_prompt"], "negative_prompt": "", "steps": INPAINT_STEPS,
                  "cfg_scale": INPAINT_GUIDANCE, "seed": seed, "seed_mode": "fixed", "variation_count": 1,
                  "lora_stack": stack, "route_trace": trace, "source_asset_id": source.id,
                  "composite": composite, "width": size[0], "height": size[1]},
    })
    return {"job_id": job.id, "status": job.status, "operation": "character_composite",
            "character": character.get("name"), "lora": lora.get("name"), "trigger": trigger,
            "person_box": list(box), "solo_size": list(solo_size), "blend_strength": strength, "seed": seed,
            "route_trace": trace}


async def _start_h3_image_face_pass(db: AsyncSession, user_id: str, project_id: str, keyframe, source, character: dict,
                                    portrait, plan: dict, box, size, body: dict) -> dict:
    """Route H (trial, December 13, 2026): MiniMax-H3-Image edits the face crop with the portrait as <Picture 2>."""
    from backend.api_errors import raise_api_error
    from backend.face_detail import FACE_CROP_SIZE, FACE_PASS_MARGIN, H3_IMAGE_FACE_PROMPT
    from backend.image_registry import _row, check_explicit_image_model
    from backend.still_routing import H3_IMAGE_KEY

    model = await _row(db, H3_IMAGE_KEY)
    if model is None:
        raise_api_error(409, "image_default_unavailable",
                        "The H3-Image face pass uses MiniMax-H3-Image, and it is not registered.")
    await check_explicit_image_model(db, model.id)
    extra = (body.get("prompt") or "").strip()
    prompt = f"{H3_IMAGE_FACE_PROMPT} {extra}".strip()
    seed = int(body["seed"]) if body.get("seed") is not None else 42
    trace = {
        "operation": "face_pass", "route": plan["route"], "model": H3_IMAGE_KEY, "pipeline": plan["pipeline"],
        "trial": True, "character": character.get("name"), "character_id": character.get("id"),
        "portrait_asset_id": portrait.id, "face_box": list(box), "margin": FACE_PASS_MARGIN,
        "crop_size": list(FACE_CROP_SIZE), "steps": plan["steps"], "seed": seed, "source_asset_id": source.id,
        "prompt": prompt, "likeness_measured": False,
    }
    keyframe.route_trace = trace
    job = await create_job(db, user_id, {
        "project_id": project_id, "type": "inpaint", "source_entity_type": "keyframe",
        "source_entity_id": keyframe.id, "model_id": model.id, "route_trace": trace, "skip_character_still": True,
        "_exec": {"model_path": model.storage_path, "machine_key": H3_IMAGE_KEY, "mode": "inpaint",
                  "face_route": "h3_image", "positive_prompt": prompt, "negative_prompt": "", "steps": plan["steps"],
                  "cfg_scale": 1.0, "seed": seed, "seed_mode": "fixed", "variation_count": 1, "lora_stack": [],
                  "route_trace": trace, "source_asset_id": source.id, "portrait_asset_id": portrait.id,
                  "face_box": list(box), "width": size[0], "height": size[1]},
    })
    return {"job_id": job.id, "status": job.status, "operation": "face_pass", "route": "h3_image",
            "character": character.get("name"), "lora": None, "trigger": None, "strength": None,
            "face_box": list(box), "seed": seed, "route_trace": trace}


async def create_job(db: AsyncSession, user_id: str, data: dict) -> Job:
    """Create a job with VRAM profiling and dispatch to Celery."""
    data = dict(data)
    width = data.pop("width", None)
    height = data.pop("height", None)
    user_params = data.pop("params", None)
    # A server-planned edit (the Klein item edit) brings its own _exec; client edit params are for plain jobs.
    edit = {} if "_exec" in data else _edit_params(data.get("type"), user_params)
    if data.get("type") in IMAGE_JOB_TYPES:
        await _prepare_image_job(db, data, width, height)
    exec_params = data.pop("_exec", None) or {}
    exec_params.update(edit)
    if edit and exec_params.get("lora_stack") and exec_params.get("positive_prompt"):
        exec_params["positive_prompt"] = with_triggers(exec_params["positive_prompt"], exec_params["lora_stack"])
    if data.get("type") in VIDEO_JOB_TYPES:
        return await _create_family_video_job(db, user_id, data)
    # VRAM profiling gate (per PRD §6.1.3)
    model_id = data.get("model_id")
    vram_estimate = None
    if model_id:
        result = await db.execute(
            select(ModelRegistry).where(ModelRegistry.id == model_id)
        )
        model = result.scalar_one_or_none()
        if model:
            try:
                from backend.hardware_profile import estimate_vram_mb, check_vram_sufficient

                vram_estimate = estimate_vram_mb(
                    model_vram_floor_mb=model.vram_floor_mb,
                    width=data.get("width", 512),
                    height=data.get("height", 512),
                    frames=data.get("frames", 1),
                    lora_count=len(data.get("lora_stack", [])),
                )
                data["vram_estimate_mb"] = vram_estimate

                is_sufficient, vram_info = check_vram_sufficient(vram_estimate)
                if not is_sufficient:
                    # Flag for Vast.ai routing — frontend must show confirmation
                    data["gpu_target"] = "vastai"
            except Exception:
                pass  # Hardware profile unavailable, proceed with local

    data.pop("vastai_offer_id", None)
    data.pop("options", None)  # video jobs consumed it in the adapter plan; no jobs column
    data.pop("model_id", None)  # used for the VRAM estimate above; not a jobs column
    job = Job(user_id=user_id, **data)
    db.add(job)
    await db.flush()

    # Dispatch to Celery queue. Redis down: 503 redis_unavailable and the job row rolls back (v1.4 A4.6).
    from backend import task_dispatch
    from backend.tasks.generation_tasks import TASK_REGISTRY, _get_queue

    task_name = TASK_REGISTRY.get(job.type)
    if task_name:
        queue = IMAGE_JOB_QUEUE if job.type in IMAGE_JOB_TYPES else _get_queue(job.priority)
        task_dispatch.dispatch(task_name, [job.id, {**data, **exec_params}], queue=queue)

    return job


async def get_job(db: AsyncSession, job_id: str) -> Job:
    result = await db.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Job not found"
        )
    return job


async def cancel_job(db: AsyncSession, job_id: str, user_id: str, is_admin: bool) -> None:
    job = await get_job(db, job_id)

    if job.status not in ("queued", "running"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot cancel job with status '{job.status}'",
        )
    if not is_admin and job.user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Can only cancel your own jobs",
        )

    job.status = "cancelled"
    job.completed_at = datetime.now(timezone.utc)
    await db.flush()
    if job.gpu_target == "vastai" and job.vastai_instance_id:
        # A cancelled cloud job must stop costing money: destroy its instance now (owner rule, December 2, 2026).
        from backend.integrations.vastai_vm import VastError
        from backend.services import paid_services

        try:
            await paid_services.terminate(db, job.vastai_instance_id)
        except VastError as exc:
            from backend.api_errors import raise_api_error

            raise_api_error(status.HTTP_503_SERVICE_UNAVAILABLE, exc.error_code,
                            "The job was cancelled but its Vast.ai instance could not be destroyed. Destroy it in "
                            "the Vast.ai console.", {"instance_id": job.vastai_instance_id})


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------

async def list_batches(
    db: AsyncSession,
    project_id: str | None = None,
    skip: int = 0,
    limit: int = 100,
) -> tuple[list[Batch], int]:
    q = select(Batch)
    cq = select(func.count()).select_from(Batch)
    if project_id:
        q = q.where(Batch.project_id == project_id)
        cq = cq.where(Batch.project_id == project_id)
    total = (await db.execute(cq)).scalar() or 0
    result = await db.execute(
        q.order_by(Batch.created_at.desc()).offset(skip).limit(limit)
    )
    return list(result.scalars().all()), total


async def create_batch(
    db: AsyncSession, user_id: str, project_id: str, name: str, job_ids: list[str]
) -> Batch:
    batch = Batch(
        project_id=project_id,
        name=name,
        created_by=user_id,
        job_count=len(job_ids),
    )
    db.add(batch)
    await db.flush()

    # Link jobs to batch
    if job_ids:
        result = await db.execute(select(Job).where(Job.id.in_(job_ids)))
        for job in result.scalars().all():
            job.batch_id = batch.id
        await db.flush()

    return batch


async def get_batch(db: AsyncSession, batch_id: str) -> Batch:
    result = await db.execute(select(Batch).where(Batch.id == batch_id))
    batch = result.scalar_one_or_none()
    if batch is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found"
        )
    return batch
