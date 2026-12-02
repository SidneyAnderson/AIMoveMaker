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

    stack = data.get("lora_stack")
    if stack:
        if project.core_video_model == "minimax_h3" and len(stack) > H3_MAX_USER_LORAS:
            raise_api_error(422, "profile_limit_violation",
                            f"At most {H3_MAX_USER_LORAS} LoRAs can be stacked on an H3 shot.",
                            {"limit": "lora_stack", "max": H3_MAX_USER_LORAS, "value": len(stack)})
        for entry in stack:
            lora = await db.get(LoRARegistry, (entry or {}).get("lora_id"))
            if lora is None or lora.core_video_model != project.core_video_model:
                raise_api_error(422, "lora_architecture_mismatch",
                                "A LoRA in the stack does not match this project's core video family.",
                                {"lora_id": (entry or {}).get("lora_id")})
    return warnings


def shot_request_for_clip(project: Project, clip: VideoClip) -> ShotRequest:
    return ShotRequest(
        project_id=project.id,
        base_variant=project.h3_base_variant,
        prompt=clip.positive_prompt,
        first_frame_asset_id=clip.first_frame_asset_id,
        last_frame_asset_id=clip.last_frame_asset_id,
        source_asset_id=clip.source_asset_id,
        edit_in_ms=clip.edit_in_ms,
        edit_out_ms=clip.edit_out_ms,
        reference_asset_ids=list(clip.reference_asset_ids or []),
        lora_stack=list(clip.lora_stack or []),
        width=project.resolution_w,
        height=project.resolution_h,
        frames=clip.frames,
        fps=clip.fps or project.fps,
        seed=clip.seed,
        clip_id=clip.id,
        steps=clip.steps,
        options=clip_options(clip),
    )


OPTION_KEYS = ("upscale_factor", "rife_multiplier", "voice_reference_asset_id")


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
                  operation_override: str | None = None) -> tuple[CoreOperation, ShotRequest, RouteTrace]:
    """Clips created before Phase 1 have no core_operation; they route as generate_shot. `operation_override`
    restore_refine runs finishing on the clip's own output (reroll-upscale)."""
    try:
        operation = parse_core_operation(operation_override or clip.core_operation or "generate_shot")
        request = shot_request_for_clip(project, clip)
        if operation_override == "restore_refine":
            request.source_asset_id = clip.output_asset_id or request.source_asset_id
        return operation, request, get_adapter(project.core_video_model).plan(operation, request)
    except RoutingError as exc:
        routing_error_to_http(exc)
