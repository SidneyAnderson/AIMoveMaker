"""Celery tasks for all generation job types.

Each task:
  1. Updates Job status to 'running' in DB
  2. Publishes progress to Redis pub/sub (channel: job:{job_id})
  3. Calls the appropriate pipeline
  4. Creates Asset record with output
  5. Updates Job status to 'done' or 'failed'
  6. Handles retries up to max_retries
"""
import asyncio
import json
import os
import traceback
from datetime import datetime, timezone

from loguru import logger

from backend.celery_app import celery_app
from backend.config import get_settings
from backend.errors import ERROR_CATALOG, get_error_details
from backend.services.job_progress import JobCancelled


PRIORITY_MAP = {"high": 9, "medium": 6, "normal": 5, "low": 2}
SETTINGS = get_settings()


def _get_queue(priority: str) -> str:
    return {"high": "high", "medium": "medium", "normal": "default", "low": "low"}.get(
        priority, "default"
    )


def _publish_progress(
    job_id: str,
    progress_pct: int,
    current_step: int,
    total_steps: int,
    status: str = "running",
    eta_seconds: int | None = None,
    stage: str | None = None,
):
    """Publish job progress to Redis pub/sub for WebSocket streaming.

    Channel: job:{job_id}
    Update interval: every call (tasks should call every 500ms during generation).
    Also stores the numbers and a heartbeat (last_progress_at) on the Job row, which the progress bar polls.
    """
    try:
        import redis
        r = redis.Redis.from_url(SETTINGS.REDIS_URL)
        payload = json.dumps({
            "job_id": job_id,
            "progress_pct": progress_pct,
            "current_step": current_step,
            "total_steps": total_steps,
            "eta_seconds": eta_seconds,
            "status": status,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "progress_stage": stage,
        })
        r.publish(f"job:{job_id}", payload)
    except Exception as e:
        logger.warning(f"Failed to publish progress for job {job_id}: {e}")
    try:
        from sqlalchemy import update
        from sqlalchemy.orm import Session

        from backend.models.job import Job
        from backend.services.job_progress import _sync_engine

        values = {"current_step": current_step, "total_steps": total_steps, "eta_seconds": eta_seconds,
                  "last_progress_at": datetime.now(timezone.utc)}
        if status == "running":
            values["progress_pct"] = progress_pct
        if stage:
            values["progress_stage"] = stage
        with Session(_sync_engine()) as session:
            session.execute(update(Job).where(Job.id == job_id).values(**values))
            session.commit()
    except Exception as e:
        logger.warning(f"Failed to store progress for job {job_id}: {e}")


def _update_batch_counters(job_id: str, terminal_status: str) -> None:
    """Increment batch done/failed counts and recompute status when a job in a batch reaches terminal state.
    Safe no-op if job has no batch_id. Uses sync engine (Celery context).
    """
    try:
        from sqlalchemy import create_engine, select
        from sqlalchemy.orm import Session
        from backend.models.job import Job
        from backend.models.batch import Batch

        sync_url = SETTINGS.DATABASE_URL.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
        engine = create_engine(sync_url)

        with Session(engine) as session:
            job = session.get(Job, job_id)
            if not job or not job.batch_id:
                return
            batch = session.get(Batch, job.batch_id)
            if not batch:
                return

            if terminal_status == "done":
                batch.done_count = (batch.done_count or 0) + 1
            elif terminal_status in ("failed", "cancelled"):
                batch.failed_count = (batch.failed_count or 0) + 1

            total = batch.job_count or 0
            done = batch.done_count or 0
            failed = batch.failed_count or 0
            completed = done + failed

            if total > 0 and completed >= total:
                batch.status = "partial_failure" if failed > 0 else "done"
            elif completed > 0:
                batch.status = "running"
            else:
                batch.status = "pending"

            session.commit()
            logger.info(f"Batch {batch.id} counters updated: {done}/{total} done, {failed} failed, status={batch.status}")

            # Extra polish: auto major snapshot when a batch completes successfully (#12)
            # Part of final tiered snapshots improvements in 13-gap closure.
            if batch.status == "done" and terminal_status == "done":
                try:
                    from backend.services.snapshot_service import create_snapshot
                    asyncio.run(create_snapshot(
                        session, batch.project_id, job.user_id,
                        "auto_event", tier="major",
                        label=f"Batch {batch.id[:8]} complete"
                    ))
                except Exception:
                    pass  # best effort
    except Exception as e:
        logger.warning(f"Failed to update batch counters for job {job_id}: {e}")


def _update_job_status(job_id: str, status: str, **extra_fields):
    """Update job status in database (synchronous, for use in Celery worker). A row the user set to `cancelled`
    stays cancelled: a task that ends after the cancel cannot mark it running, done or failed."""
    try:
        from sqlalchemy import create_engine, update
        from sqlalchemy.orm import Session
        from backend.models.job import Job

        # Use synchronous engine for Celery tasks
        sync_url = SETTINGS.DATABASE_URL.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
        engine = create_engine(sync_url)

        with Session(engine) as session:
            values = {"status": status}
            if status == "running":
                values["started_at"] = datetime.now(timezone.utc)
            elif status in ("done", "failed", "cancelled"):
                values["completed_at"] = datetime.now(timezone.utc)
            values.update(extra_fields)

            stmt = update(Job).where(Job.id == job_id)
            if status != "cancelled":
                stmt = stmt.where(Job.status != "cancelled")
            changed = session.execute(stmt.values(**values)).rowcount
            session.commit()
            if not changed:
                logger.info(f"Job {job_id} was not set to {status}: it was cancelled (or is gone)")
                return

            if status in ("done", "failed", "cancelled"):
                try:
                    _update_batch_counters(job_id, status)
                except Exception:
                    pass  # best-effort
    except Exception as e:
        logger.error(f"Failed to update job {job_id} status: {e}")


def _create_asset_record(
    job_id: str,
    project_id: str,
    asset_type: str,
    asset_subtype: str,
    storage_path: str,
    mime_type: str,
    file_size_bytes: int,
    width: int | None = None,
    height: int | None = None,
    duration_ms: int | None = None,
) -> str:
    """Create an Asset record in the database. Returns asset ID."""
    import uuid
    try:
        from sqlalchemy import create_engine, insert
        from sqlalchemy.orm import Session
        from backend.models.asset import Asset

        sync_url = SETTINGS.DATABASE_URL.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
        engine = create_engine(sync_url)

        asset_id = str(uuid.uuid4())
        with Session(engine) as session:
            session.execute(
                insert(Asset).values(
                    id=asset_id,
                    project_id=project_id,
                    job_id=job_id,
                    type=asset_type,
                    subtype=asset_subtype,
                    storage_path=storage_path,
                    mime_type=mime_type,
                    file_size_bytes=file_size_bytes,
                    width=width,
                    height=height,
                    duration_ms=duration_ms,
                )
            )
            session.commit()
        return asset_id
    except Exception as e:
        logger.error(f"Failed to create asset record: {e}")
        raise


def _record_image_lineage(asset_id: str, job_id: str, params: dict, seed=None, full_render: dict | None = None) -> None:
    """Asset library: version and lineage (model, seed, prompt, base image) for a still or edit. Never fails a job."""
    try:
        from backend.services.asset_library import lineage_for_image_job

        with _sync_session() as session:
            lineage_for_image_job(session, asset_id, job_id, {**params, **({"seed": seed} if seed is not None
                                                                           and seed != -1 else {}),
                                                              **({"full_render": full_render} if full_render else {})})
            session.commit()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Could not record lineage for asset {asset_id}: {e}")


def _get_output_dir(project_id: str, asset_type: str) -> str:
    """Get output directory for generated assets."""
    subdir = {"image": "images", "video": "video", "audio": "audio"}.get(asset_type, "misc")
    output_dir = os.path.join(SETTINGS.STORAGE_BASE_PATH, "outputs", project_id, subdir)
    os.makedirs(output_dir, exist_ok=True)
    return output_dir


def _get_optimization_params() -> dict:
    """Get hardware-dependent optimization parameters."""
    try:
        from backend.hardware_profile import get_hardware_profile
        strategy = get_hardware_profile()
        return {
            "precision": strategy.precision,
            "use_xformers": strategy.use_xformers,
        }
    except Exception:
        return {"precision": "fp16", "use_xformers": False}


def _resolve_asset_paths(params: dict) -> None:
    """
    If the caller passed asset IDs (preferred from modern UI flows like Canvas),
    resolve them to real filesystem storage_path values using the sync DB session.

    Mutates `params` in place, populating the classic *_path keys that the
    pipelines and older flows expect.
    """
    try:
        from sqlalchemy import create_engine, select
        from sqlalchemy.orm import Session
        from backend.models.asset import Asset

        source_asset_id = params.get("source_asset_id") or params.get("source_image_asset_id")
        mask_asset_id = params.get("mask_asset_id") or params.get("mask_image_asset_id")
        portrait_asset_id = params.get("portrait_asset_id")

        if not source_asset_id and not mask_asset_id and not portrait_asset_id:
            return

        sync_url = SETTINGS.DATABASE_URL.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
        engine = create_engine(sync_url)

        with Session(engine) as session:
            if portrait_asset_id and not params.get("portrait_image_path"):
                portrait = session.get(Asset, portrait_asset_id)
                if portrait:
                    params["portrait_image_path"] = portrait.storage_path

            if source_asset_id and not params.get("source_image_path"):
                asset = session.execute(
                    select(Asset).where(Asset.id == source_asset_id)
                ).scalar_one_or_none()
                if asset:
                    params["source_image_path"] = asset.storage_path

            if mask_asset_id and not params.get("mask_image_path"):
                asset = session.execute(
                    select(Asset).where(Asset.id == mask_asset_id)
                ).scalar_one_or_none()
                if asset:
                    params["mask_image_path"] = asset.storage_path
    except Exception as e:
        logger.warning(f"Could not resolve asset IDs to paths: {e}")


def keyframe_id_for(params: dict) -> str | None:
    """The keyframe an image job renders for. Jobs posted for a keyframe carry it as their source entity."""
    if params.get("keyframe_id"):
        return params["keyframe_id"]
    if params.get("source_entity_type") == "keyframe":
        return params.get("source_entity_id")
    return None


def keyframe_candidate_update(selected: str | None, candidates: list | None, mode: str,
                              asset_ids: list[str]) -> tuple[str | None, list[str]]:
    """A fresh render (t2i) replaces the carousel and selects its first still. An edit (inpaint / outpaint / i2i)
    keeps the earlier stills as alternatives, adds the edit and selects it, so the original stays one click away."""
    if not asset_ids:
        return selected, list(candidates or [])
    if mode in ("inpaint", "outpaint", "i2i"):
        prior = [a for a in (candidates or []) if a not in asset_ids]
        if selected and selected not in prior and selected not in asset_ids:
            prior.append(selected)
        return asset_ids[0], [*prior, *asset_ids]
    return asset_ids[0], list(asset_ids)


def _run_face_pass(pipeline, gen_kwargs: dict, params: dict):
    """Face detail pass (v1.6 C5 route B): crop the face with a margin to 1024x1024, inpaint it with FLUX and the
    character's keeper LoRA, paste it back through the face mask. The still keeps its size."""
    import shutil
    import tempfile

    from PIL import Image

    from backend.face_detail import FACE_PASS_MARGIN, crop_face, face_pass_mask, paste_face

    source = Image.open(params["source_image_path"]).convert("RGB")
    box = tuple(int(v) for v in params["face_box"])
    crop, dest = crop_face(source, box, margin=FACE_PASS_MARGIN)
    mask = face_pass_mask(box, dest, crop.size)
    work = tempfile.mkdtemp(prefix="facepass-")
    try:
        crop_path, mask_path = os.path.join(work, "crop.png"), os.path.join(work, "mask.png")
        crop.save(crop_path)
        mask.save(mask_path)
        if params.get("face_route") == "h3_image":
            # Route H (trial): H3-Image edits the whole crop with the portrait as <Picture 2>; only the face mask
            # region goes back into the still, as in route B.
            portrait = Image.open(params["portrait_image_path"]).convert("RGB")
            result = pipeline.h3_image_render(
                gen_kwargs["model_path"], gen_kwargs["positive_prompt"], width=crop.width, height=crop.height,
                seed=int(params.get("seed") or 42), lora_stack=None, output_dir=gen_kwargs["output_dir"],
                references=[crop, portrait])
        else:
            kwargs = dict(gen_kwargs, source_image_path=crop_path, mask_image_path=mask_path,
                          denoise_strength=float(params.get("denoise_strength") or 0.6))
            result = pipeline.generate_inpaint(**kwargs)
        edited = Image.open(result.output_path).convert("RGB")
        out = paste_face(source, edited, dest, mask)
        out.save(result.output_path)
        result.width, result.height = out.size
        result.file_size_bytes = os.path.getsize(result.output_path)
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _composite_inpaint(pipeline, gen_kwargs: dict, image, mask, prompt: str, strength: float, work: str, tag: str,
                       lora_stack=None):
    """One FLUX inpaint of the region around `mask`, at a whitelist size, pasted back through the mask only.
    Returns (new image, the pipeline's result record) or (image, None) when the mask is empty."""
    from PIL import Image

    from backend import character_composite as cc

    region = cc.blend_region(mask, image.size)
    if region is None:
        return image, None
    rx, ry, rw, rh = region
    gen_w, gen_h = cc.solo_size_for(rw, rh)
    resample = getattr(Image, "Resampling", Image).LANCZOS
    crop_path, mask_path = os.path.join(work, f"{tag}_crop.png"), os.path.join(work, f"{tag}_mask.png")
    image.crop((rx, ry, rx + rw, ry + rh)).resize((gen_w, gen_h), resample).save(crop_path)
    mask_crop = mask.crop((rx, ry, rx + rw, ry + rh)).resize((gen_w, gen_h), resample)
    mask_crop.save(mask_path)
    kwargs = dict(gen_kwargs, positive_prompt=prompt, source_image_path=crop_path, mask_image_path=mask_path,
                  denoise_strength=strength)
    if lora_stack is not None:
        kwargs["lora_stack"] = lora_stack
    result = pipeline.generate_inpaint(**kwargs)
    edited = Image.open(result.output_path).convert("RGB")
    return cc.paste_region(image, edited, region, mask_crop), result


def _run_character_composite(pipeline, gen_kwargs: dict, params: dict, sam_runner=None):
    """Character composite (owner request, December 19, 2026; see backend/character_composite.py).

    1. Render the character alone with their keeper LoRA (mirrored when `flip` is set).
    2. SAM 3.1 cuts that person out, and finds the person already in the box (plus any remove_boxes, the parts
       of them that reach outside it).
    3. Clean plate: one inpaint with no LoRA paints the old person out at full strength.
    4. The cutout is placed in the box, colour-matched to the old person (who was lit by the scene).
    5. One LoRA inpaint blends a thin band around the new silhouette. Its interior, face included, is never redrawn.
    """
    import shutil
    import tempfile
    import uuid

    from PIL import Image, ImageFilter, ImageOps

    from backend import character_composite as cc
    from backend.services.job_progress import report_stage

    comp = params["composite"]
    original = Image.open(params["source_image_path"]).convert("RGB")
    plate = original
    box = tuple(int(v) for v in comp["person_box"])
    x, y, w, h = box
    work = tempfile.mkdtemp(prefix="composite-")
    try:
        report_stage("character composite: solo render")
        solo_w, solo_h = comp["solo_size"]
        solo_result = pipeline.generate_t2i(**dict(gen_kwargs, positive_prompt=comp["solo_prompt"],
                                                   width=solo_w, height=solo_h))
        solo_path = os.path.join(work, "solo.png")
        shutil.copyfile(solo_result.output_path, solo_path)
        os.remove(solo_result.output_path)
        pipeline.unload()  # SAM 3.1 runs in the audio venv on the same card

        report_stage("character composite: cutting out")
        solo_mask_path = os.path.join(work, "solo_mask.png")
        cc.run_sam_mask(solo_path, solo_mask_path, comp["sam_dir"], text="person", runner=sam_runner)
        old_mask = None
        if comp.get("remove_existing", True):
            old_mask_path = os.path.join(work, "old_mask.png")
            cc.run_sam_mask(params["source_image_path"], old_mask_path, comp["sam_dir"],
                            box_xyxy=[x, y, x + w, y + h], runner=sam_runner)
            parts = [Image.open(old_mask_path).convert("L")]
            for i, (rx, ry, rw, rh) in enumerate(comp.get("remove_boxes") or []):
                part_path = os.path.join(work, f"remove_{i}.png")
                cc.run_sam_mask(params["source_image_path"], part_path, comp["sam_dir"],
                                box_xyxy=[rx, ry, rx + rw, ry + rh], runner=sam_runner)
                parts.append(Image.open(part_path).convert("L"))
            old_mask = cc.union(parts)
        solo = Image.open(solo_path).convert("RGB")
        solo_mask = Image.open(solo_mask_path).convert("L")
        if comp.get("flip"):
            solo, solo_mask = ImageOps.mirror(solo), ImageOps.mirror(solo_mask)
        bbox = cc.mask_bbox(solo_mask)
        if bbox is None:
            raise cc.CompositeError("mask_empty", "SAM 3.1 found no person in the solo render.")

        if old_mask is not None and cc.mask_bbox(old_mask) is not None:
            report_stage("character composite: clean plate")
            grown = cc.grow(old_mask, cc.PLATE_GROW_PX)
            plate, _ = _composite_inpaint(pipeline, gen_kwargs, plate, grown, comp.get("plate_prompt") or cc.PLATE_PROMPT,
                                          1.0, work, "plate", lora_stack=[])

        report_stage("character composite: placing")
        place = cc.placement(bbox, box, plate.size)
        rgb, alpha = cc.place_person(solo, solo_mask, place, plate.size)
        if old_mask is not None:
            rgb = cc.match_colour(rgb, alpha, original, old_mask,
                                  float(comp.get("colour_match", cc.COLOUR_MATCH_DEFAULT)))
        composite = plate.copy()
        composite.paste(rgb, (0, 0), alpha.filter(ImageFilter.GaussianBlur(radius=1)))

        report_stage("character composite: blending")
        mask = cc.blend_mask(alpha, None, int(comp.get("band_px", cc.BAND_PX_DEFAULT)))
        out, result = _composite_inpaint(pipeline, gen_kwargs, composite, mask, comp["blend_prompt"],
                                         float(comp.get("blend_strength", cc.BLEND_STRENGTH_DEFAULT)), work, "blend")
        if result is None:  # nothing to blend: keep the placed composite as it is
            result = solo_result
            result.output_path = os.path.join(gen_kwargs["output_dir"], f"{uuid.uuid4()}.png")
        out.save(result.output_path)
        result.width, result.height = out.size
        result.file_size_bytes = os.path.getsize(result.output_path)
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _sync_session():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    sync_url = SETTINGS.DATABASE_URL.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
    return Session(create_engine(sync_url))


def _prepare_klein_item_edit(params: dict) -> dict | None:
    """A Klein item edit loads no character LoRA. It edits at Klein's size, with faces masked out."""
    trace = dict((params.get("route_trace") or {}))
    if trace.get("operation") != "item_edit":
        return None
    from PIL import Image

    from backend.klein_edit import stage_item_edit_inputs
    from backend.models.asset import Asset
    from backend.models.model_registry import ModelRegistry

    params["lora_stack"] = []
    params["mode"] = "inpaint"
    params["width"] = trace.get("width") or params.get("width")
    params["height"] = trace.get("height") or params.get("height")
    if trace.get("prompt"):
        params["positive_prompt"] = trace["prompt"]
    with _sync_session() as session:
        model = session.query(ModelRegistry).filter(ModelRegistry.machine_key == trace.get("model")).one_or_none()
        asset = session.get(Asset, trace.get("source_asset_id"))
        storage = model.storage_path if model is not None else ""
        source_path = asset.storage_path if asset is not None else ""
        source_id = asset.id if asset is not None else ""
    if not storage:
        raise RuntimeError("FLUX 3 Image Klein weights are not configured.")
    if not source_path or not os.path.isfile(source_path):
        raise RuntimeError("The still to edit is not on disk.")
    params["model_path"] = storage
    before = Image.open(source_path).convert("RGB")
    staged = stage_item_edit_inputs(
        before, trace.get("resize"), trace.get("face_boxes"), bool(trace.get("protect_faces", True)),
        os.path.join(_get_output_dir(params["project_id"], "image"), f"item-edit-{params.get('source_entity_id', 'still')}"))
    params["source_image_path"] = staged["source_image_path"]
    params["mask_image_path"] = staged["mask_image_path"]
    resize = trace.get("resize") or {}
    return {
        "before": before,
        "before_id": source_id,
        "canvas": (int(resize.get("canvas_width") or before.width), int(resize.get("canvas_height") or before.height)),
        "boxes": trace.get("face_boxes") or [],
        "keyframe_id": params.get("source_entity_id"),
        "trace": trace,
    }


def _record_stages(job_id: str, stage_log) -> None:
    """v1.6 C16-05: per-stage peak RAM and VRAM go into the job's RouteTrace."""
    try:
        from backend.models.job import Job

        with _sync_session() as session:
            job = session.get(Job, job_id)
            if job is None:
                return
            trace = dict(job.route_trace or {})
            trace["stages"] = list(stage_log.stages)
            trace["ram_available_at_start_gb"] = round(stage_log.job_ram_available / 1024**3, 2)
            trace["ram_budget_gb"] = round(stage_log.job_ram_budget / 1024**3, 2)
            job.route_trace = trace
            session.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Could not record stage memory for job {job_id}: {exc}")


def _fit_still_to_canvas(result, trace: dict | None):
    """C6-05: a still generated at a larger whitelisted size is center-cropped and downscaled to the canvas. The full
    render is kept beside the cut as <name>_full<ext> (KEEP_FULL_STILLS) and noted on the result as `full_render`."""
    resize = (trace or {}).get("resize") or {}
    canvas_w, canvas_h = resize.get("canvas_width"), resize.get("canvas_height")
    if not canvas_w or not canvas_h or (result.width, result.height) == (canvas_w, canvas_h):
        return result
    from PIL import Image

    from backend.resolutions import apply_center_downscale

    full = Image.open(result.output_path).convert("RGB")
    fitted = apply_center_downscale(full, int(canvas_w), int(canvas_h))
    if getattr(SETTINGS, "KEEP_FULL_STILLS", True):
        stem, ext = os.path.splitext(result.output_path)
        full_path = f"{stem}_full{ext}"
        os.replace(result.output_path, full_path)
        result.full_render = {"file": os.path.basename(full_path), "width": full.width, "height": full.height,
                              "file_size_bytes": os.path.getsize(full_path)}
    fitted.save(result.output_path)
    result.width, result.height = fitted.size
    result.file_size_bytes = os.path.getsize(result.output_path)
    return result


def _finish_klein_item_edit(result, klein: dict):
    """Crop the Klein result back to the canvas and decide whether the likeness still holds."""
    import os

    from backend.klein_edit import assess_likeness, fit_edited_still
    from backend.models.keyframe import Keyframe

    canvas_w, canvas_h = klein["canvas"]
    fitted = fit_edited_still(result.output_path, canvas_w, canvas_h)
    result.width, result.height = fitted.size
    result.file_size_bytes = os.path.getsize(result.output_path)
    decision = assess_likeness(klein["before"], fitted, klein["boxes"], klein["before_id"], result.output_path)
    klein["decision"] = decision
    trace = dict(klein["trace"])
    trace.update({"auto_accept": decision["auto_accept"], "show_both_versions": decision["show_both_versions"],
                  "likeness_reasons": decision["reasons"], "versions": decision["versions"],
                  "likeness_measured": decision.get("measured")})
    with _sync_session() as session:
        keyframe = session.get(Keyframe, klein["keyframe_id"]) if klein.get("keyframe_id") else None
        if keyframe is not None:
            keyframe.route_trace = trace
            if decision["show_both_versions"]:
                keyframe.candidate_asset_ids = [klein["before_id"]]
            session.commit()
    return result


def _attach_klein_asset(job_id: str, klein: dict, after_asset_id: str) -> None:
    """Keep both versions when the likeness check fails. Auto-accept selects the edit."""
    from backend.models.keyframe import Keyframe

    decision = klein.get("decision") or {}
    with _sync_session() as session:
        keyframe = session.get(Keyframe, klein.get("keyframe_id")) if klein.get("keyframe_id") else None
        if keyframe is None:
            return
        trace = dict(keyframe.route_trace or {})
        versions = {"before": klein["before_id"], "after": after_asset_id}
        trace["versions"] = versions
        trace["auto_accept"] = bool(decision.get("auto_accept"))
        trace["show_both_versions"] = bool(decision.get("show_both_versions"))
        trace["likeness_reasons"] = list(decision.get("reasons") or [])
        keyframe.route_trace = trace
        if decision.get("show_both_versions"):
            keyframe.candidate_asset_ids = [klein["before_id"], after_asset_id]
        elif decision.get("auto_accept"):
            keyframe.selected_asset_id = after_asset_id
        session.commit()
    _ = job_id


# ---------------------------------------------------------------------------
# Image Generation Task
# ---------------------------------------------------------------------------

@celery_app.task(bind=True, name="tasks.image_generation", max_retries=2)
def image_generation_task(self, job_id: str, params: dict):
    """Image generation — T2I, I2I, inpaint, outpaint.

    params expected keys:
      - project_id, model_path, mode (t2i/i2i/inpaint/outpaint)
      - positive_prompt, negative_prompt, width, height, steps, cfg_scale
      - seed, seed_mode, variation_count, lora_stack
      - source_image_path (for i2i/inpaint), mask_image_path (for inpaint)
      - expand_direction, expand_amount (for outpaint)
      - denoise_strength (for i2i/inpaint)
      - cn_* fields for ControlNet
    """
    logger.info(f"Image generation job {job_id} started", extra={"job_id": job_id})
    _update_job_status(job_id, "running")
    from backend.services.job_progress import job_progress

    with job_progress(job_id) as reporter:
        try:
            reporter.stage_update("starting", pct=0)
            return _image_generation_body(self, job_id, params, reporter)
        except JobCancelled:
            # The row already says cancelled (the user did it): leave it so, keep nothing, do not retry.
            logger.info(f"Image job {job_id} was cancelled; it stopped at its next progress report")
            reporter.finish("cancelled")
            return {"job_id": job_id, "status": "cancelled"}


def _image_job_label(params: dict) -> str:
    mode = params.get("mode", "t2i")
    if mode == "inpaint" and params.get("face_box"):
        return "face pass"
    if mode == "inpaint" and params.get("composite"):
        return "character composite"
    if mode == "inpaint" and (params.get("route_trace") or {}).get("operation") == "item_edit":
        return "item edit"
    return {"t2i": "still", "i2i": "image to image", "inpaint": "inpaint", "outpaint": "outpaint"}.get(mode, mode)


class JobCancelledDuringExpansion(JobCancelled):
    """The user cancelled an H3-Image job while its prompt was being expanded: stop instead of rendering."""


def _job_status(job_id: str) -> str | None:
    try:
        from backend.models.job import Job

        with _sync_session() as session:
            job = session.get(Job, job_id)
            return job.status if job is not None else None
    except Exception:  # noqa: BLE001
        return None


def _wants_prompt_expansion(params: dict) -> bool:
    """MiniMax-H3-Image text-to-image only: edits and reference renders keep the user's words (the vendor's edit
    expander is not released). A keyframe turns it off with expand_prompt = false; the install with
    H3_IMAGE_PE_ENABLED = false."""
    if params.get("mode", "t2i") != "t2i" or params.get("expand_prompt") is False:
        return False
    if not getattr(SETTINGS, "H3_IMAGE_PE_ENABLED", False) or not (params.get("positive_prompt") or "").strip():
        return False
    try:
        from backend.pipelines.image import model_family

        return model_family(params.get("model_path") or "") == "h3_image"
    except Exception:  # noqa: BLE001
        return False


def _expand_h3_image_prompt(job_id: str, params: dict, reporter, pipeline) -> None:
    """Expand a short H3-Image prompt with MiniMax-H3-Image-PE before the render (December 15, 2026). The expansion
    replaces params["positive_prompt"] for this job; the user's words, the expansion and its timing go into the job's
    RouteTrace, the still's lineage and the keyframe (params.prompt_expansion), so the UI shows what was rendered
    and a re-render of the same words reuses the expansion instead of starting the 18 GB expander again. A prompt
    that is itself the saved expansion (the user adopted it) is rendered as written. When the expander is missing or
    fails, the job renders the user's words and records why."""
    from backend.engines import h3_image_pe

    original = params["positive_prompt"].strip()
    keyframe_id = keyframe_id_for(params)
    cached = None
    if keyframe_id:
        try:
            from backend.models.keyframe import Keyframe

            with _sync_session() as session:
                kf = session.get(Keyframe, keyframe_id)
                cached = dict((kf.params or {}).get("prompt_expansion") or {}) if kf is not None else None
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Could not read the saved prompt expansion for keyframe {keyframe_id}: {exc}")
    record: dict = {"original": original, "model": h3_image_pe.SERVED_NAME}
    if cached and cached.get("expanded") and original == cached["expanded"].strip():
        record.update(status="already_expanded", expanded=original)
    elif cached and cached.get("expanded") and cached.get("original") == original:
        record.update({k: cached.get(k) for k in ("expanded", "aspect_ratio", "timing_s", "usage", "reasoning_chars")},
                      status="reused")
    else:
        reporter.stage_update("expanding the prompt (MiniMax-H3-Image-PE)", pct=3)
        try:
            pipeline.unload()  # the expander takes most of the card; one model at a time
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Could not unload the image pipeline before the prompt expander: {exc}")
        log_path = os.path.join(SETTINGS.STORAGE_BASE_PATH or ".", "logs", f"h3_image_pe_{job_id}.log")
        try:
            seed = params.get("seed")
            result = h3_image_pe.expand_prompt(
                original, seed=seed if isinstance(seed, int) and seed >= 0 else None, log_path=log_path,
                on_stage=lambda stage: reporter.stage_update(stage, pct=3),
                should_stop=lambda: _job_status(job_id) == "cancelled")
            record.update(status="expanded", expanded=result.caption, aspect_ratio=result.aspect_ratio,
                          timing_s=result.timing_s, usage=result.usage, reasoning_chars=result.reasoning_chars)
        except h3_image_pe.PromptExpansionUnavailable as exc:
            record.update(status="unavailable", reason=str(exc))
        except Exception as exc:  # noqa: BLE001  (failed, timed out, refused): render the user's words
            record.update(status="failed", reason=str(exc)[:2000], log=str(log_path))
        if record["status"] != "expanded":
            logger.warning(f"Job {job_id}: prompt expansion {record['status']}: {record.get('reason')}")
        if _job_status(job_id) == "cancelled":
            raise JobCancelledDuringExpansion(job_id)
    if record.get("expanded"):
        params["positive_prompt"] = record["expanded"]
    params["prompt_expansion"] = record
    trace = dict(params.get("route_trace") or {})
    trace["prompt_expansion"] = record
    if record["status"] in ("unavailable", "failed"):
        trace.setdefault("warnings", []).append(f"prompt_expansion_{record['status']}")
    params["route_trace"] = trace
    try:
        from backend.models.job import Job

        with _sync_session() as session:
            job = session.get(Job, job_id)
            if job is not None:
                job.route_trace = {**(job.route_trace or {}), "prompt_expansion": record,
                                   **({"warnings": trace["warnings"]} if trace.get("warnings") else {})}
            if keyframe_id:
                from backend.models.keyframe import Keyframe

                kf = session.get(Keyframe, keyframe_id)
                kp = dict(kf.params or {}) if kf is not None else None
                if kp is not None and record["status"] in ("expanded", "reused"):
                    kp.pop("prompt_expansion_error", None)
                    kp["prompt_expansion"] = {k: record.get(k) for k in ("original", "expanded", "aspect_ratio",
                                                                         "timing_s", "usage", "reasoning_chars",
                                                                         "model")}
                    kf.params = kp
                elif kp is not None and record["status"] in ("unavailable", "failed"):
                    # Shown in the storyboard: this still rendered the user's words, and why.
                    kp["prompt_expansion_error"] = {"original": original, "status": record["status"],
                                                    "reason": (record.get("reason") or "")[:500], "job_id": job_id}
                    kf.params = kp
            session.commit()
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Could not record the prompt expansion for job {job_id}: {exc}")


def _image_generation_body(self, job_id: str, params: dict, reporter):

    _resolve_asset_paths(params)

    try:
        from backend.gpu_preflight import check_gpu_preflight, slow_weight_warning

        check_gpu_preflight()
        warning = slow_weight_warning(params.get("model_path"))
        if warning:
            logger.warning(warning)
        from backend.pipelines.image import get_image_pipeline

        # Image jobs share the gpu_h3 worker (diffusers 0.43 + peft). One model family on the card at a time.
        try:
            from backend.engines.h3_worker import unload_warm

            unload_warm()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"Could not release the warm H3 runtime before an image job: {exc}")
        pipeline = get_image_pipeline()
        from backend.model_manager import get_model_manager

        stage_log = get_model_manager().start_job()  # v1.6 C16: RAM budget fixed at job start
        opt = _get_optimization_params()
        klein = _prepare_klein_item_edit(params)

        project_id = params["project_id"]
        mode = params.get("mode", "t2i")
        output_dir = _get_output_dir(project_id, "image")
        variation_count = params.get("variation_count", 1)

        asset_ids = []
        if _wants_prompt_expansion(params):
            _expand_h3_image_prompt(job_id, params, reporter, pipeline)

        label = _image_job_label(params)
        steps = int(params.get("steps", 30) or 30)
        for var_idx in range(variation_count):
            prefix = f"candidate {var_idx + 1} of {variation_count}: " if variation_count > 1 else ""
            reporter.phase(f"{prefix}{label}: loading model", base=5 + 90 * var_idx / variation_count,
                           span=90 / variation_count, units=steps, unit_offset=var_idx * steps,
                           total_units=variation_count * steps)

            def progress_cb(step, total, _prefix=prefix):
                reporter.step(step, total, stage=f"{_prefix}denoising")
                pct = reporter.pct
                self.update_state(
                    state="PROGRESS",
                    meta={"progress_pct": pct, "current_step": reporter.current_step,
                          "total_steps": reporter.total_steps},
                )

            gen_kwargs = {
                "model_path": params["model_path"],
                "positive_prompt": params["positive_prompt"],
                "negative_prompt": params.get("negative_prompt", ""),
                "width": params.get("width", 512),
                "height": params.get("height", 512),
                "steps": params.get("steps", 30),
                "cfg_scale": params.get("cfg_scale", 7.0),
                "seed": params.get("seed", -1),
                "seed_mode": params.get("seed_mode", "random"),
                "lora_stack": params.get("lora_stack", []),
                "output_dir": output_dir,
                "precision": opt["precision"],
                "use_xformers": opt["use_xformers"],
                "progress_callback": progress_cb,
                "variation_index": var_idx,  # seed_mode "variation": candidate i uses seed + i
            }

            # Mode-specific kwargs
            if mode == "t2i":
                gen_kwargs["sampler"] = params.get("sampler")
                gen_kwargs["scheduler"] = params.get("scheduler")
                # ControlNet
                if params.get("cn_enabled"):
                    gen_kwargs["controlnet_path"] = params.get("controlnet_path")
                    gen_kwargs["controlnet_image"] = params.get("controlnet_image")
                    gen_kwargs["controlnet_strength"] = params.get("cn_strength", 1.0)
                result = pipeline.generate_t2i(**gen_kwargs)
                result = _fit_still_to_canvas(result, params.get("route_trace"))
            elif mode == "i2i":
                gen_kwargs["source_image_path"] = params["source_image_path"]
                gen_kwargs["denoise_strength"] = params.get("denoise_strength", 0.75)
                result = pipeline.generate_i2i(**gen_kwargs)
            elif mode == "inpaint" and params.get("face_box"):
                result = _run_face_pass(pipeline, gen_kwargs, params)
            elif mode == "inpaint" and params.get("composite"):
                result = _run_character_composite(pipeline, gen_kwargs, params)
            elif mode == "inpaint":
                gen_kwargs["source_image_path"] = params["source_image_path"]
                gen_kwargs["mask_image_path"] = params["mask_image_path"]
                gen_kwargs["denoise_strength"] = params.get("denoise_strength", 1.0)
                result = pipeline.generate_inpaint(**gen_kwargs)
                if klein is not None:
                    result = _finish_klein_item_edit(result, klein)
            elif mode == "outpaint":
                gen_kwargs["source_image_path"] = params["source_image_path"]
                gen_kwargs["expand_direction"] = params.get("expand_direction", "right")
                gen_kwargs["expand_amount"] = params.get("expand_amount", 256)
                result = pipeline.generate_outpaint(**gen_kwargs)
            else:
                raise ValueError(f"Unknown image mode: {mode}")

            reporter.stage_update(f"{prefix}{label}: saving", reset_steps=False)
            # Determine subtype
            subtype_map = {"t2i": "still", "i2i": "i2i", "inpaint": "inpaint", "outpaint": "outpaint"}
            asset_subtype = subtype_map.get(mode, "still")

            asset_id = _create_asset_record(
                job_id=job_id,
                project_id=project_id,
                asset_type="image",
                asset_subtype=asset_subtype,
                storage_path=result.output_path,
                mime_type=result.mime_type,
                file_size_bytes=result.file_size_bytes,
                width=result.width,
                height=result.height,
            )
            asset_ids.append(asset_id)
            _record_image_lineage(asset_id, job_id, params, getattr(result, "seed", None),
                                  getattr(result, "full_render", None))
            if klein is not None:
                _attach_klein_asset(job_id, klein, asset_id)

        _record_stages(job_id, stage_log)
        _update_job_status(job_id, "done", progress_pct=100)
        reporter.finish("done")

        # Advanced notification + prompt history (medium items as advanced features)
        try:
            import asyncio
            from backend.models.user import User
            from backend.services.notification_service import send_notification_to_user
            from backend.services.prompt_service import create_history

            sync_url = SETTINGS.DATABASE_URL.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
            engine = create_engine(sync_url)
            with Session(engine) as session:
                job = session.get(Job, job_id)
                if job:
                    owner = session.get(User, job.user_id)
                    if owner:
                        # Run async notif + history in sync Celery task context
                        async def _deliver():
                            await send_notification_to_user(
                                session, owner, "job_completed", job.project_id,
                                {"job_id": job_id, "type": job.type, "asset_count": len(asset_ids)}
                            )
                            try:
                                await create_history(session, job.user_id, {
                                    "prompt_text": params.get("prompt", ""),
                                    "negative_prompt": params.get("negative_prompt"),
                                    "model_id": params.get("model_id"),
                                    "params": {k: params.get(k) for k in ["steps", "cfg_scale", "width", "height", "mode"] if k in params},
                                    "job_id": job_id,
                                    "project_id": job.project_id,
                                })
                            except Exception:
                                pass
                        asyncio.run(_deliver())
        except Exception as e:
            logger.warning(f"Failed to send advanced notification for job {job_id}: {e}")

        logger.info(f"Image generation job {job_id} completed, {len(asset_ids)} assets created")

        # Wire the new stills back to the keyframe (candidate carousel). A Klein item edit wires its own versions.
        try:
            keyframe_id = keyframe_id_for(params)
            if keyframe_id and asset_ids and klein is None:
                from backend.models.keyframe import Keyframe

                with _sync_session() as session:
                    kf = session.get(Keyframe, keyframe_id)
                    if kf:
                        kf.selected_asset_id, kf.candidate_asset_ids = keyframe_candidate_update(
                            kf.selected_asset_id, kf.candidate_asset_ids, mode, asset_ids)
                        session.commit()
                        logger.info(f"Updated keyframe {keyframe_id} with {len(asset_ids)} candidate assets")
        except Exception as e:
            logger.warning(f"Failed to wire candidates to keyframe: {e}")

        return {"job_id": job_id, "status": "done", "asset_ids": asset_ids}

    except JobCancelledDuringExpansion:
        # The job row already says cancelled (the user did it); leave it so, and render nothing.
        logger.info(f"Image job {job_id} was cancelled while its prompt was being expanded; nothing rendered")
        reporter.finish("cancelled")
        return {"job_id": job_id, "status": "cancelled"}
    except Exception as e:
        from backend.gpu_preflight import GpuBusyExternal
        from backend.pipelines.image import LoraLoadFailed

        error_msg = str(e)
        error_tb = traceback.format_exc()
        logger.error(f"Image generation job {job_id} failed: {error_msg}\n{error_tb}")
        if isinstance(e, LoraLoadFailed):
            error_code = "lora_load_failed"
        elif getattr(e, "error_code", None) == "insufficient_memory":
            error_code = "insufficient_memory"
        elif isinstance(e, GpuBusyExternal):
            error_code = "gpu_busy_external"
        elif type(e).__name__ == "CompositeError":  # a composite step (SAM, empty mask) failed: retrying repeats it
            error_code = e.error_code
        else:
            error_code = "image_generation_error"
        _update_job_status(
            job_id, "failed",
            error_code=error_code,
            error_msg=error_msg[:1000],
            progress_pct=0,
        )
        reporter.finish("failed")

        # A failed LoRA or a busy GPU is a hard stop. Retrying would repeat the same failure.
        if error_code == "image_generation_error" and self.request.retries < self.max_retries:
            raise self.retry(exc=e, countdown=30)
        return {"job_id": job_id, "status": "failed", "error": error_msg}


# ---------------------------------------------------------------------------
# Video Generation Task
# ---------------------------------------------------------------------------

@celery_app.task(bind=True, name="tasks.video_generation", max_retries=2)
def video_generation_task(self, job_id: str, params: dict):
    """Video generation — T2V, I2V, V2V."""
    logger.info(f"Video generation job {job_id} started", extra={"job_id": job_id})
    _update_job_status(job_id, "running")
    _publish_progress(job_id, 0, 0, params.get("steps", 30), "running")

    try:
        from backend.pipelines.video import get_video_pipeline

        pipeline = get_video_pipeline()
        opt = _get_optimization_params()

        project_id = params["project_id"]
        output_dir = _get_output_dir(project_id, "video")

        def progress_cb(step, total):
            pct = int(step / total * 100)
            _publish_progress(job_id, pct, step, total, "running")
            self.update_state(
                state="PROGRESS",
                meta={"progress_pct": pct, "current_step": step, "total_steps": total},
            )

        result = pipeline.generate(
            model_path=params["model_path"],
            architecture=params.get("architecture", "ltxv"),
            mode=params.get("mode", "i2v"),
            positive_prompt=params["positive_prompt"],
            negative_prompt=params.get("negative_prompt", ""),
            source_image_path=params.get("source_image_path"),
            source_video_path=params.get("source_video_path"),
            width=params.get("width", 1280),
            height=params.get("height", 720),
            frames=params.get("frames", 49),
            fps=params.get("fps", 24),
            steps=params.get("steps", 30),
            cfg_scale=params.get("cfg_scale", 7.0),
            motion_strength=params.get("motion_strength"),
            seed=params.get("seed", -1),
            lora_stack=params.get("lora_stack", []),
            output_dir=output_dir,
            precision=opt["precision"],
            use_xformers=opt["use_xformers"],
            progress_callback=progress_cb,
        )

        mode = params.get("mode", "i2v")
        subtype_map = {"t2v": "clip", "i2v": "clip", "v2v": "v2v"}
        asset_subtype = subtype_map.get(mode, "clip")

        asset_id = _create_asset_record(
            job_id=job_id,
            project_id=project_id,
            asset_type="video",
            asset_subtype=asset_subtype,
            storage_path=result.output_path,
            mime_type=result.mime_type,
            file_size_bytes=result.file_size_bytes,
            width=result.width,
            height=result.height,
            duration_ms=result.duration_ms,
        )

        _update_job_status(job_id, "done", progress_pct=100)
        _publish_progress(job_id, 100, params.get("steps", 30), params.get("steps", 30), "done")

        logger.info(f"Video generation job {job_id} completed, asset {asset_id}")
        return {"job_id": job_id, "status": "done", "asset_id": asset_id}

    except Exception as e:
        error_msg = str(e)
        logger.error(f"Video generation job {job_id} failed: {error_msg}")
        _update_job_status(job_id, "failed", error_code="video_generation_error", error_msg=error_msg[:1000])  # uses central catalog (#11)
        _publish_progress(job_id, 0, 0, 0, "failed")
        if self.request.retries < self.max_retries:
            raise self.retry(exc=e, countdown=30)
        return {"job_id": job_id, "status": "failed", "error": error_msg}


# ---------------------------------------------------------------------------
# Audio Generation Task
# ---------------------------------------------------------------------------

@celery_app.task(bind=True, name="tasks.audio_generation", max_retries=2)
def audio_generation_task(self, job_id: str, params: dict):
    """Audio generation — music, sfx, tts, lipsync."""
    logger.info(f"Audio generation job {job_id} started", extra={"job_id": job_id})
    _update_job_status(job_id, "running")
    from backend.services.job_progress import job_progress

    with job_progress(job_id) as reporter:
        reporter.stage_update("starting", pct=0)
        return _audio_generation_body(self, job_id, params, reporter)


def _audio_generation_body(self, job_id: str, params: dict, reporter):
    try:
        from backend.pipelines.audio import get_audio_pipeline

        pipeline = get_audio_pipeline()
        project_id = params["project_id"]
        output_dir = _get_output_dir(project_id, "audio")
        subtype = params.get("subtype", "music")
        kind = {"music": "music", "sfx": "sound effect", "tts": "speech", "lipsync": "lipsync"}.get(subtype, subtype)
        stage_names = {1: f"loading {kind} model", 2: f"generating {kind}", 3: f"saving {kind}"}

        def progress_cb(step, total):
            if reporter._units != total:
                reporter.phase(kind, base=5, span=90, units=total)
            reporter.step(step, total, stage=stage_names.get(step, f"{kind}: step {step} of {total}"))
            self.update_state(
                state="PROGRESS",
                meta={"progress_pct": reporter.pct, "current_step": reporter.current_step,
                      "total_steps": reporter.total_steps},
            )

        if subtype == "music":
            result = pipeline.generate_music(
                prompt=params.get("prompt", ""),
                duration_seconds=params.get("duration_seconds", 10.0),
                model_name=params.get("model_name", "facebook/musicgen-small"),
                output_dir=output_dir,
                progress_callback=progress_cb,
            )
            asset_subtype = "music"
            mime_type = result.mime_type
        elif subtype == "sfx":
            result = pipeline.generate_sfx(
                prompt=params.get("prompt", ""),
                duration_seconds=params.get("duration_seconds", 5.0),
                model_name=params.get("model_name", "facebook/audiogen-medium"),
                output_dir=output_dir,
                progress_callback=progress_cb,
            )
            asset_subtype = "sfx"
            mime_type = result.mime_type
        elif subtype == "tts":
            result = pipeline.generate_tts(
                text=params.get("prompt", ""),
                model_name=params.get("model_name", "tts_models/en/ljspeech/tacotron2-DDC"),
                speaker=params.get("speaker"),
                language=params.get("language"),
                output_dir=output_dir,
                progress_callback=progress_cb,
            )
            asset_subtype = "tts"
            mime_type = result.mime_type
        elif subtype == "lipsync":
            lip_result = pipeline.generate_lipsync(
                audio_path=params["audio_path"],
                video_path=params["video_path"],
                output_dir=output_dir,
                wav2lip_checkpoint=params.get("wav2lip_checkpoint", "wav2lip_gan.pth"),
                progress_callback=progress_cb,
            )
            asset_id = _create_asset_record(
                job_id=job_id,
                project_id=project_id,
                asset_type="video",
                asset_subtype="lipsync",
                storage_path=lip_result.output_path,
                mime_type=lip_result.mime_type,
                file_size_bytes=lip_result.file_size_bytes,
                duration_ms=lip_result.duration_ms,
            )
            _update_job_status(job_id, "done", progress_pct=100)
            reporter.finish("done")
            return {"job_id": job_id, "status": "done", "asset_id": asset_id}
        else:
            raise ValueError(f"Unknown audio subtype: {subtype}")

        asset_id = _create_asset_record(
            job_id=job_id,
            project_id=project_id,
            asset_type="audio",
            asset_subtype=asset_subtype,
            storage_path=result.output_path,
            mime_type=mime_type,
            file_size_bytes=result.file_size_bytes,
            duration_ms=result.duration_ms,
        )

        _update_job_status(job_id, "done", progress_pct=100)
        reporter.finish("done")

        logger.info(f"Audio generation job {job_id} completed, asset {asset_id}")
        return {"job_id": job_id, "status": "done", "asset_id": asset_id}

    except Exception as e:
        error_msg = str(e)
        logger.error(f"Audio generation job {job_id} failed: {error_msg}")
        _update_job_status(job_id, "failed", error_code="audio_generation_error", error_msg=error_msg[:1000])  # central catalog (#11)
        _publish_progress(job_id, 0, 0, 0, "failed")
        if self.request.retries < self.max_retries:
            raise self.retry(exc=e, countdown=30)
        return {"job_id": job_id, "status": "failed", "error": error_msg}


# ---------------------------------------------------------------------------
# Interpolation Task (RIFE)
# ---------------------------------------------------------------------------

@celery_app.task(bind=True, name="tasks.interpolation", max_retries=2)
def interpolation_task(self, job_id: str, params: dict):
    """RIFE frame interpolation."""
    logger.info(f"Interpolation job {job_id} started", extra={"job_id": job_id})
    _update_job_status(job_id, "running")
    _publish_progress(job_id, 0, 0, 100, "running")

    try:
        from backend.pipelines.interpolation import get_rife_pipeline

        pipeline = get_rife_pipeline()
        project_id = params["project_id"]
        output_dir = _get_output_dir(project_id, "video")

        multiplier_str = params.get("rife_multiplier", "2x")
        multiplier = int(multiplier_str.replace("x", ""))

        def progress_cb(current, total):
            pct = int(current / total * 100) if total > 0 else 0
            _publish_progress(job_id, pct, int(current), int(total), "running")
            self.update_state(
                state="PROGRESS",
                meta={"progress_pct": pct, "current_step": int(current), "total_steps": int(total)},
            )

        result = pipeline.interpolate(
            input_video_path=params["input_video_path"],
            multiplier=multiplier,
            scene_cut_detect=params.get("scene_cut_detect", True),
            output_dir=output_dir,
            fps=params.get("fps", 24),
            progress_callback=progress_cb,
        )

        asset_id = _create_asset_record(
            job_id=job_id,
            project_id=project_id,
            asset_type="video",
            asset_subtype="interpolated",
            storage_path=result.output_path,
            mime_type=result.mime_type,
            file_size_bytes=result.file_size_bytes,
            duration_ms=result.duration_ms,
        )

        _update_job_status(job_id, "done", progress_pct=100)
        _publish_progress(job_id, 100, 100, 100, "done")

        logger.info(f"Interpolation job {job_id} completed, asset {asset_id}")
        return {"job_id": job_id, "status": "done", "asset_id": asset_id}

    except Exception as e:
        error_msg = str(e)
        logger.error(f"Interpolation job {job_id} failed: {error_msg}")
        _update_job_status(job_id, "failed", error_code="interpolation_error", error_msg=error_msg[:1000])
        _publish_progress(job_id, 0, 0, 0, "failed")
        if self.request.retries < self.max_retries:
            raise self.retry(exc=e, countdown=30)
        return {"job_id": job_id, "status": "failed", "error": error_msg}


# ---------------------------------------------------------------------------
# Render Task (FFmpeg)
# ---------------------------------------------------------------------------

@celery_app.task(bind=True, name="tasks.render", max_retries=2)
def render_task(self, job_id: str, params: dict):
    """Render — FFmpeg timeline assembly.

    Assembles all video clips and mixes audio tracks.
    """
    import subprocess

    logger.info(f"Render job {job_id} started", extra={"job_id": job_id})
    _update_job_status(job_id, "running")
    _publish_progress(job_id, 0, 0, 100, "running")

    try:
        project_id = params["project_id"]
        output_dir = os.path.join(
            SETTINGS.STORAGE_BASE_PATH, "outputs", project_id, "exports"
        )
        os.makedirs(output_dir, exist_ok=True)

        video_clips = params.get("video_clips", [])
        audio_clips = params.get("audio_clips", [])
        resolution = params.get("resolution", "1280x720")
        fps = params.get("fps", 24)
        codec = params.get("codec", "libx264")
        bitrate = params.get("bitrate", "8M")
        audio_codec = params.get("audio_codec", "aac")
        export_format = params.get("export_format", "mp4")

        import uuid

        _publish_progress(job_id, 10, 10, 100, "running")

        # --- PNG Sequence Export Path (item 5) ---
        if export_format == "png_sequence":
            seq_dir = os.path.join(output_dir, f"png_seq_{uuid.uuid4().hex[:12]}")
            os.makedirs(seq_dir, exist_ok=True)

            if not video_clips:
                raise ValueError("No video clips provided for PNG sequence export")

            concat_path = os.path.join(output_dir, f"_concat_{job_id}.txt")
            with open(concat_path, "w") as f:
                for clip in video_clips:
                    clip_path = clip.get("asset_path", "")
                    if clip_path and os.path.exists(clip_path):
                        f.write(f"file '{clip_path}'\n")

            width, height = resolution.split("x")
            pattern = os.path.join(seq_dir, "frame_%04d.png")

            cmd = [
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0", "-i", concat_path,
                "-vf", f"scale={width}:{height},fps={fps}",
                "-vsync", "vfr",
                pattern,
            ]

            _publish_progress(job_id, 30, 30, 100, "running")

            result = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
            if result.returncode != 0:
                raise RuntimeError(f"FFmpeg PNG sequence failed: {result.stderr[:500]}")

            try:
                os.remove(concat_path)
            except Exception:
                pass

            _publish_progress(job_id, 80, 80, 100, "running")

            # Package as ZIP for easy download
            import zipfile
            zip_filename = f"png_sequence_{uuid.uuid4().hex[:12]}.zip"
            zip_path = os.path.join(output_dir, zip_filename)

            with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
                for root, dirs, files in os.walk(seq_dir):
                    for file in files:
                        if file.endswith('.png'):
                            zipf.write(os.path.join(root, file), file)

            # Cleanup raw PNGs
            try:
                import shutil
                shutil.rmtree(seq_dir)
            except Exception:
                pass

            file_size = os.path.getsize(zip_path)

            asset_id = _create_asset_record(
                job_id=job_id,
                project_id=project_id,
                asset_type="video",
                asset_subtype="export",
                storage_path=zip_path,
                mime_type="application/zip",
                file_size_bytes=file_size,
                width=int(width),
                height=int(height),
                duration_ms=0,
            )

            _update_job_status(job_id, "done", progress_pct=100)
            _publish_progress(job_id, 100, 100, 100, "done")

            logger.info(f"PNG sequence export job {job_id} completed, asset {asset_id}")
            return {"job_id": job_id, "status": "done", "asset_id": asset_id}

        # --- Default MP4 render path ---
        filename = f"render_{uuid.uuid4().hex[:12]}.mp4"
        output_path = os.path.join(output_dir, filename)

        _publish_progress(job_id, 10, 10, 100, "running")

        # Build FFmpeg concat filter for video clips
        if video_clips:
            # Create concat file for video clips
            concat_path = os.path.join(output_dir, f"_concat_{job_id}.txt")
            with open(concat_path, "w") as f:
                for clip in video_clips:
                    clip_path = clip.get("asset_path", "")
                    if clip_path and os.path.exists(clip_path):
                        f.write(f"file '{clip_path}'\n")

            cmd = [
                "ffmpeg", "-y",
                "-f", "concat", "-safe", "0", "-i", concat_path,
            ]

            # Add audio if available
            for i, ac in enumerate(audio_clips):
                audio_path = ac.get("asset_path", "")
                if audio_path and os.path.exists(audio_path):
                    cmd.extend(["-i", audio_path])

            width, height = resolution.split("x")
            cmd.extend([
                "-vf", f"scale={width}:{height}",
                "-c:v", codec,
                "-b:v", bitrate,
                "-r", str(fps),
                "-c:a", audio_codec,
                "-pix_fmt", "yuv420p",
                output_path,
            ])

            _publish_progress(job_id, 30, 30, 100, "running")

            result = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
            if result.returncode != 0:
                raise RuntimeError(f"FFmpeg render failed: {result.stderr[:500]}")

            # Cleanup concat file
            try:
                os.remove(concat_path)
            except Exception:
                pass
        else:
            # No video clips — create empty file
            raise ValueError("No video clips provided for render")

        _publish_progress(job_id, 90, 90, 100, "running")

        file_size = os.path.getsize(output_path)

        # Get duration
        try:
            probe = subprocess.run(
                ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", output_path],
                capture_output=True, text=True,
            )
            duration_ms = int(float(probe.stdout.strip()) * 1000)
        except Exception:
            duration_ms = 0

        w, h = resolution.split("x")
        asset_id = _create_asset_record(
            job_id=job_id,
            project_id=project_id,
            asset_type="video",
            asset_subtype="export",
            storage_path=output_path,
            mime_type="video/mp4",
            file_size_bytes=file_size,
            width=int(w),
            height=int(h),
            duration_ms=duration_ms,
        )

        _update_job_status(job_id, "done", progress_pct=100)
        _publish_progress(job_id, 100, 100, 100, "done")

        logger.info(f"Render job {job_id} completed, asset {asset_id}")

        # Advanced notification for render complete
        try:
            import asyncio
            from backend.models.user import User
            from backend.services.notification_service import send_notification_to_user
            sync_url = SETTINGS.DATABASE_URL.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
            engine = create_engine(sync_url)
            with Session(engine) as session:
                job = session.get(Job, job_id)
                if job:
                    owner = session.get(User, job.user_id)
                    if owner:
                        asyncio.run(send_notification_to_user(
                            session, owner, "render_complete", job.project_id,
                            {"job_id": job_id, "asset_id": asset_id}
                        ))
        except Exception as e:
            logger.warning(f"Failed to send render notification: {e}")

        # Auto tiered snapshot on render complete (low item polish)
        try:
            import asyncio
            from backend.services.snapshot_service import create_snapshot
            sync_url = SETTINGS.DATABASE_URL.replace("+aiosqlite", "").replace("+asyncpg", "+psycopg2")
            engine = create_engine(sync_url)
            with Session(engine) as session:
                job = session.get(Job, job_id)
                if job:
                    asyncio.run(create_snapshot(session, job.project_id, job.user_id, "auto_event", tier="major", label=f"Render {job_id[:8]}"))
        except Exception:
            pass

        return {"job_id": job_id, "status": "done", "asset_id": asset_id}

    except Exception as e:
        error_msg = str(e)
        logger.error(f"Render job {job_id} failed: {error_msg}")
        _update_job_status(job_id, "failed", error_code="render_error", error_msg=error_msg[:1000])  # central catalog (#11)
        _publish_progress(job_id, 0, 0, 0, "failed")
        if self.request.retries < self.max_retries:
            raise self.retry(exc=e, countdown=30)
        return {"job_id": job_id, "status": "failed", "error": error_msg}


# ---------------------------------------------------------------------------
# Export Task
# ---------------------------------------------------------------------------

@celery_app.task(bind=True, name="tasks.export", max_retries=2)
def export_task(self, job_id: str, params: dict):
    """Export — final encode with specified format, resolution, bitrate."""
    import subprocess

    logger.info(f"Export job {job_id} started", extra={"job_id": job_id})
    _update_job_status(job_id, "running")
    _publish_progress(job_id, 0, 0, 100, "running")

    try:
        project_id = params["project_id"]
        source_path = params["source_path"]
        output_format = params.get("format", "mp4")
        resolution = params.get("resolution", "1920x1080")
        fps = params.get("fps", 24)
        codec = params.get("codec", "libx264")
        bitrate = params.get("bitrate", "8M")
        audio_codec = params.get("audio_codec", "aac")

        output_dir = os.path.join(
            SETTINGS.STORAGE_BASE_PATH, "outputs", project_id, "exports"
        )
        os.makedirs(output_dir, exist_ok=True)

        import uuid
        filename = f"export_{uuid.uuid4().hex[:12]}.{output_format}"
        output_path = os.path.join(output_dir, filename)

        _publish_progress(job_id, 20, 20, 100, "running")

        width, height = resolution.split("x")
        cmd = [
            "ffmpeg", "-y",
            "-i", source_path,
            "-vf", f"scale={width}:{height}",
            "-c:v", codec,
            "-b:v", bitrate,
            "-r", str(fps),
            "-c:a", audio_codec,
            "-ar", "48000",
            "-ac", "2",
            "-pix_fmt", "yuv420p",
            output_path,
        ]

        result = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
        if result.returncode != 0:
            raise RuntimeError(f"FFmpeg export failed: {result.stderr[:500]}")

        _publish_progress(job_id, 90, 90, 100, "running")

        file_size = os.path.getsize(output_path)

        try:
            probe = subprocess.run(
                ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1", output_path],
                capture_output=True, text=True,
            )
            duration_ms = int(float(probe.stdout.strip()) * 1000)
        except Exception:
            duration_ms = 0

        mime_map = {"mp4": "video/mp4", "mkv": "video/x-matroska", "webm": "video/webm"}

        asset_id = _create_asset_record(
            job_id=job_id,
            project_id=project_id,
            asset_type="video",
            asset_subtype="export",
            storage_path=output_path,
            mime_type=mime_map.get(output_format, "video/mp4"),
            file_size_bytes=file_size,
            width=int(width),
            height=int(height),
            duration_ms=duration_ms,
        )

        _update_job_status(job_id, "done", progress_pct=100)
        _publish_progress(job_id, 100, 100, 100, "done")

        logger.info(f"Export job {job_id} completed, asset {asset_id}")
        return {"job_id": job_id, "status": "done", "asset_id": asset_id}

    except Exception as e:
        error_msg = str(e)
        logger.error(f"Export job {job_id} failed: {error_msg}")
        _update_job_status(job_id, "failed", error_code="export_error", error_msg=error_msg[:1000])
        _publish_progress(job_id, 0, 0, 0, "failed")
        if self.request.retries < self.max_retries:
            raise self.retry(exc=e, countdown=30)
        return {"job_id": job_id, "status": "failed", "error": error_msg}


# Task registry for dispatching by job type
TASK_REGISTRY = {
    "image_generation": "tasks.image_generation",
    "video_generation": "tasks.video_generation",
    "audio_generation": "tasks.audio_generation",
    "interpolation": "tasks.interpolation",
    "inpaint": "tasks.image_generation",
    "outpaint": "tasks.image_generation",
    "render": "tasks.render",
    "export": "tasks.export",
}
