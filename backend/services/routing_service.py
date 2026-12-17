"""Core-operation routing on the API side (v1.4 A5 PROFILE-04, A7 LORA-01/03, A8.4, A19; v1.5 B4, B6).

- validate_clip(): the checks POST/PATCH videoclips must run against the project's lock.
- plan_for_clip(): ask the family adapter which internal route an operation takes (stored as Job.route_trace).
- can_see_internal_routes(): Admin and the project's Engineer see `mode` / `route_trace`; Creative and Viewer
  do not (CORE-03, CORE-06).
"""
from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.core_video import H3_MAX_USER_LORAS
from backend.models.lora_registry import LoRARegistry
from backend.models.model_registry import ModelRegistry
from backend.models.project import Project
from backend.models.project_member import ProjectMember
from backend.models.user import User
from backend.models.video_clip import VideoClip
from backend.models.workflow_profile import WorkflowProfile
from backend.pipelines.adapters import (
    CoreOperation, RouteTrace, RoutingError, ShotRequest, get_adapter, parse_core_operation,
)
from backend.services.profile_service import enforce_profile


def routing_error_to_http(exc: RoutingError) -> None:
    code = status.HTTP_409_CONFLICT if exc.error_code == "core_model_required" else 422
    raise_api_error(code, exc.error_code, exc.message, exc.detail or None)


async def can_see_internal_routes(db: AsyncSession, user: User, project_id: str) -> bool:
    if user.global_role == "admin":
        return True
    result = await db.execute(select(ProjectMember.role).where(
        ProjectMember.project_id == project_id, ProjectMember.user_id == user.id))
    return "engineer" in set(result.scalars().all())


async def validate_clip(db: AsyncSession, project: Project, data: dict) -> list:
    """Run the lock checks on clip fields being set. Returns profile warnings. Raises the addendum error codes."""
    if data.get("core_operation") is not None:
        try:
            parse_core_operation(data["core_operation"])
        except RoutingError as exc:
            routing_error_to_http(exc)
    await validate_force_audio(db, project, data)
    if not project.core_video_model or not project.workflow_profile_id:
        return []  # unassigned project: editing allowed, generation refused later (v1.5 B2-04)

    profile = await db.get(WorkflowProfile, project.workflow_profile_id)
    warnings = enforce_profile(profile, frames=data.get("frames"), fps=data.get("fps"), mode=data.get("mode"))

    if data.get("model_id"):
        model = await db.get(ModelRegistry, data["model_id"])
        if model is None or model.core_video_model != project.core_video_model:
            raise_api_error(422, "core_model_mismatch",
                            "That model does not belong to this project's core video family.",
                            {"model_id": data["model_id"]})

    validate_prompt_fields(data)

    stack = data.get("lora_stack")
    if stack:
        loras = []
        for entry in stack:
            lora = await db.get(LoRARegistry, (entry or {}).get("lora_id"))
            if lora is None or lora.core_video_model != project.core_video_model:
                raise_api_error(422, "lora_architecture_mismatch",
                                "A LoRA in the stack does not match this project's core video family.",
                                {"lora_id": (entry or {}).get("lora_id")})
            if (entry or {}).get("slot") not in (None, *LORA_SLOTS):
                raise_api_error(422, "profile_limit_violation", f"LoRA slot must be one of {list(LORA_SLOTS)}.",
                                {"limit": "lora_slot", "value": entry.get("slot")})
            loras.append(lora)
        # v1.5 B6-03 / Note N4-02: the limit counts the LoRAs that run in one render (the stage12 slot).
        stage12 = [e for e, lora in zip(stack, loras) if entry_slot(e, lora) == "stage12"]
        if project.core_video_model == "minimax_h3" and len(stage12) > H3_MAX_USER_LORAS:
            raise_api_error(422, "profile_limit_violation",
                            f"At most {H3_MAX_USER_LORAS} LoRAs can be stacked on an H3 shot.",
                            {"limit": "lora_stack", "max": H3_MAX_USER_LORAS, "value": len(stage12)})
    return warnings


FORCE_AUDIO_MODES = ("off", "mux_only", "latent_lock")


async def validate_force_audio(db: AsyncSession, project: Project, data: dict) -> None:
    """GEN-H3-06: the shot panel's forced-audio row. The mode is one of FORCE_AUDIO_MODES and the file is one of
    this project's audio assets."""
    from backend.models.asset import Asset

    mode = data.get("force_audio_mode")
    if mode is not None and mode not in FORCE_AUDIO_MODES:
        raise_api_error(422, "invalid_force_audio_mode", f"Forced audio mode must be one of {list(FORCE_AUDIO_MODES)}.",
                        {"value": mode})
    asset_id = data.get("force_audio_asset_id")
    if asset_id:
        asset = await db.get(Asset, asset_id)
        if asset is None or asset.project_id != project.id or asset.type != "audio":
            raise_api_error(422, "force_audio_not_audio", "The forced audio must be an audio file in this project.",
                            {"asset_id": asset_id})


LORA_SLOTS = ("stage12", "upscale", "vocal")


def entry_slot(entry: dict, lora: LoRARegistry | None = None) -> str:
    """Note N4-01: the entry's slot, else the LoRA's default slot; `general` means stage12."""
    slot = (entry or {}).get("slot") or (lora.default_slot if lora is not None else None) or "stage12"
    return "stage12" if slot == "general" else slot


def validate_prompt_fields(data: dict) -> None:
    """Note N1-03 / N2-01: committed structured prompt and RefMods are validated; the draft buffer is not."""
    from backend.h3_prompt import validate_refmods, validate_structured_prompt

    problems = validate_refmods(data.get("refmods_json")) if "refmods_json" in data else []
    if data.get("structured_prompt_json") is not None:
        problems += validate_structured_prompt(data["structured_prompt_json"], data.get("refmods_json"),
                                               len(data.get("reference_asset_ids") or []))
    if problems:
        raise_api_error(422, "prompt_invalid", "The structured prompt or RefMods are not valid.",
                        {"problems": problems})


def shot_request_for_clip(project: Project, clip: VideoClip) -> ShotRequest:
    from backend.h3_prompt import refmod_slots, render_h3_prompt

    # Note N1-04: a committed structured prompt replaces positive_prompt. N2-01: RefMod pictures follow the
    # clip's own references in slot order; the first Audio slot is the voice reference.
    prompt = render_h3_prompt(clip.structured_prompt_json) if clip.structured_prompt_json else clip.positive_prompt
    pictures, voice = refmod_slots(clip.refmods_json)
    refs = list(clip.reference_asset_ids or [])
    refs += [a for a in pictures if a not in refs]
    options = clip_options(clip)
    if voice and "voice_reference_asset_id" not in options:
        options["voice_reference_asset_id"] = voice
    return ShotRequest(
        project_id=project.id,
        base_variant=project.h3_base_variant,
        prompt=prompt,
        first_frame_asset_id=clip.first_frame_asset_id,
        last_frame_asset_id=clip.last_frame_asset_id,
        source_asset_id=clip.source_asset_id,
        edit_in_ms=clip.edit_in_ms,
        edit_out_ms=clip.edit_out_ms,
        reference_asset_ids=refs,
        lora_stack=list(clip.lora_stack or []),
        width=project.resolution_w,
        height=project.resolution_h,
        frames=clip.frames,
        fps=clip.fps or project.fps,
        seed=clip.seed,
        clip_id=clip.id,
        steps=clip.steps,
        options=options,
    )


OPTION_KEYS = ("upscale_factor", "rife_multiplier", "voice_reference_asset_id", "continue_quality_base",
               "multi_character_route")


def clip_options(clip: VideoClip) -> dict:
    """Phase 3 operation options: clip.params keys plus the clip's own overlap and forced-audio fields."""
    params = clip.params or {}
    opts = {k: params[k] for k in OPTION_KEYS if params.get(k) is not None}
    if clip.overlap_frames:
        opts["overlap_frames"] = clip.overlap_frames
    if clip.force_audio_asset_id and clip.force_audio_mode != "off":
        opts.update(force_audio_asset_id=clip.force_audio_asset_id, force_audio_mode=clip.force_audio_mode)
    if clip.rife_enabled and "rife_multiplier" not in opts and clip.core_operation == "restore_refine":
        opts["rife_multiplier"] = clip.rife_multiplier
    return opts


def plan_for_clip(project: Project, clip: VideoClip,
                  operation_override: str | None = None,
                  extra_options: dict | None = None) -> tuple[CoreOperation, ShotRequest, RouteTrace]:
    """Clips created before Phase 1 have no core_operation; they route as generate_shot. `operation_override`
    restore_refine runs finishing on the clip's own output (reroll-upscale)."""
    try:
        operation = parse_core_operation(operation_override or clip.core_operation or "generate_shot")
        request = shot_request_for_clip(project, clip)
        if extra_options:
            request.options.update(extra_options)
        if operation_override == "restore_refine":
            request.source_asset_id = clip.output_asset_id or request.source_asset_id
        return operation, request, get_adapter(project.core_video_model).plan(operation, request)
    except RoutingError as exc:
        routing_error_to_http(exc)
