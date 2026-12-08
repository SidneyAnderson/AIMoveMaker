"""Model registry and LoRA registry service.

Phase 1 adds the multi-user library rules (v1.4 A4.4 VIS-01 to VIS-05, A4.2, A6.4, A7.1 LORA-01/02/10):
- `global` rows are visible to every authenticated user; `user` rows only to their owner and Admins.
- A row the caller cannot see answers 404 (not 403) so its existence does not leak, except for Admins.
- Defaults: Admin registrations are `global`, everyone else's are `user` (VIS-04).
- Visibility changes: Admin on any row, an owner on their own rows.
- Delete: Admin, or the owner of a `user` row, and only when no active project or job references it
  (409 resource_in_use). Deletion stays a soft delete (is_active=false), as in v1.
"""
from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.core_video import VISIBILITY
from backend.models.lora_registry import LoRARegistry
from backend.models.model_registry import ModelRegistry
from backend.models.user import User


def _is_admin(user: User | None) -> bool:
    return user is not None and user.global_role == "admin"


def _visible(cls, user: User | None):
    """SQL filter for rows `user` may see. user=None means an internal (system) caller."""
    if user is None or _is_admin(user):
        return True
    return or_(cls.visibility == "global", cls.owner_id == user.id)


def _check_visibility_value(value: str | None) -> None:
    if value is not None and value not in VISIBILITY:
        raise_api_error(422, "profile_limit_violation", f"visibility must be one of {list(VISIBILITY)}")


def _apply_owner_defaults(user: User, data: dict) -> None:
    _check_visibility_value(data.get("visibility"))
    data["owner_id"] = user.id
    if not data.get("visibility"):
        data["visibility"] = "global" if _is_admin(user) else "user"


def _check_can_manage(user: User, row, action: str) -> None:
    if _is_admin(user):
        return
    if row.owner_id != user.id:
        raise_api_error(status.HTTP_403_FORBIDDEN, "insufficient_role",
                        f"Only an Admin or the owner can {action} this entry.")
    if action == "delete" and row.visibility != "user":
        raise_api_error(status.HTTP_403_FORBIDDEN, "insufficient_role",
                        "Only an Admin can delete a global entry.")


async def _active_references(db: AsyncSession, model_id: str | None = None, lora_id: str | None = None) -> int:
    """Clips/keyframes/audio clips in projects that are not completed, or queued/running jobs on them (IMPORT-13)."""
    from backend.models.audio_clip import AudioClip
    from backend.models.keyframe import Keyframe
    from backend.models.project import Project
    from backend.models.storyboard import Storyboard
    from backend.models.timeline import Timeline
    from backend.models.track import Track
    from backend.models.video_clip import VideoClip

    count = 0
    if model_id:
        for q in (
            select(func.count()).select_from(VideoClip).join(Track, Track.id == VideoClip.track_id)
            .join(Timeline, Timeline.id == Track.timeline_id).join(Project, Project.id == Timeline.project_id)
            .where(VideoClip.model_id == model_id, Project.state != "completed"),
            select(func.count()).select_from(AudioClip).join(Track, Track.id == AudioClip.track_id)
            .join(Timeline, Timeline.id == Track.timeline_id).join(Project, Project.id == Timeline.project_id)
            .where(AudioClip.model_id == model_id, Project.state != "completed"),
            select(func.count()).select_from(Keyframe).join(Storyboard, Storyboard.id == Keyframe.storyboard_id)
            .join(Project, Project.id == Storyboard.project_id)
            .where(Keyframe.model_id == model_id, Project.state != "completed"),
        ):
            count += (await db.execute(q)).scalar() or 0
    if lora_id:
        # lora_stack is JSON; match the id text inside it (portable across SQLite and PostgreSQL).
        rows = await db.execute(
            select(VideoClip.lora_stack).join(Track, Track.id == VideoClip.track_id)
            .join(Timeline, Timeline.id == Track.timeline_id).join(Project, Project.id == Timeline.project_id)
            .where(Project.state != "completed"))
        count += sum(1 for (stack,) in rows if any((e or {}).get("lora_id") == lora_id for e in (stack or [])))
    return count


# ---------------------------------------------------------------------------
# Model Registry
# ---------------------------------------------------------------------------

async def list_models(
    db: AsyncSession,
    type_filter: str | None = None,
    architecture: str | None = None,
    skip: int = 0,
    limit: int = 100,
    user: User | None = None,
    core_video_model: str | None = None,
    role: str | None = None,
    layout: str | None = None,
) -> tuple[list[ModelRegistry], int]:
    conds = [ModelRegistry.is_active == True, _visible(ModelRegistry, user)]  # noqa: E712
    if type_filter:
        conds.append(ModelRegistry.type == type_filter)
    if architecture:
        conds.append(ModelRegistry.architecture == architecture)
    if core_video_model:
        conds.append(ModelRegistry.core_video_model == core_video_model)
    if role:
        conds.append(ModelRegistry.role == role)
    if layout:
        conds.append(ModelRegistry.layout == layout)
    q = select(ModelRegistry).where(*conds)
    cq = select(func.count()).select_from(ModelRegistry).where(*conds)
    total = (await db.execute(cq)).scalar() or 0
    result = await db.execute(q.order_by(ModelRegistry.added_at.desc()).offset(skip).limit(limit))
    return list(result.scalars().all()), total


async def register_model(db: AsyncSession, user_id: str, data: dict, user: User | None = None) -> ModelRegistry:
    # Check name uniqueness
    existing = await db.execute(
        select(ModelRegistry).where(ModelRegistry.name == data.get("name"))
    )
    if existing.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Model with this name already exists",
        )

    # Check sha256_hash deduplication
    sha = data.get("sha256_hash")
    if sha:
        dup = await db.execute(
            select(ModelRegistry).where(ModelRegistry.sha256_hash == sha)
        )
        existing_model = dup.scalar_one_or_none()
        if existing_model:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Model with same sha256 already exists: {existing_model.name}",
            )

    if user is not None:
        _apply_owner_defaults(user, data)
    data = {k: v for k, v in data.items() if v is not None}
    model = ModelRegistry(added_by=user_id, **data)
    db.add(model)
    await db.flush()
    return model


async def get_model(db: AsyncSession, model_id: str, user: User | None = None) -> ModelRegistry:
    result = await db.execute(
        select(ModelRegistry).where(ModelRegistry.id == model_id, _visible(ModelRegistry, user)))
    model = result.scalar_one_or_none()
    if model is None:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Model not found")
    return model


async def update_model(db: AsyncSession, model_id: str, data: dict, user: User | None = None) -> ModelRegistry:
    model = await get_model(db, model_id, user)
    if user is not None:
        _check_can_manage(user, model, "change")
        # License acknowledgement and measured VRAM fit are Admin decisions (IMG-GATE-01/02, IMG-10).
        if not _is_admin(user) and any(k in data for k in ("license_authorization_status", "fits_target_vram")):
            raise_api_error(status.HTTP_403_FORBIDDEN, "insufficient_role",
                            "Only an Admin can record a license authorization or a VRAM fit.")
    if data.get("license_authorization_status") not in (None, "not_required", "required_missing", "recorded"):
        raise_api_error(422, "profile_limit_violation", "Unknown license_authorization_status.")
    _check_visibility_value(data.get("visibility"))
    if isinstance(data.get("description"), str):
        data["description"] = data["description"].strip()  # "" clears it on purpose; the app never refills ""
    for key, value in data.items():
        if value is not None and hasattr(model, key):
            setattr(model, key, value)
    await db.flush()
    return model


async def delete_model(db: AsyncSession, model_id: str, user: User | None = None) -> None:
    model = await get_model(db, model_id, user)
    if user is not None:
        _check_can_manage(user, model, "delete")
    if await _active_references(db, model_id=model.id):
        raise_api_error(status.HTTP_409_CONFLICT, "resource_in_use",
                        "An active project or job still references this model.")
    model.is_active = False  # Soft delete
    await db.flush()


# ---------------------------------------------------------------------------
# LoRA Registry
# ---------------------------------------------------------------------------

async def list_loras(
    db: AsyncSession,
    architecture: str | None = None,
    skip: int = 0,
    limit: int = 100,
    user: User | None = None,
    core_video_model: str | None = None,
    base_model: str | None = None,
    target_partition: str | None = None,
    project_id: str | None = None,
    nsfw: bool | None = None,
    counts: dict | None = None,
) -> tuple[list[LoRARegistry], int]:
    conds = [LoRARegistry.is_active == True, _visible(LoRARegistry, user)]  # noqa: E712
    if project_id:
        # LORA-01: the project filter shows only LoRAs of the project's video family, silently.
        from backend.models.project import Project

        project = await db.get(Project, project_id)
        core_video_model = project.core_video_model if project else "__none__"
    if architecture:
        conds.append(LoRARegistry.architecture == architecture)
    if core_video_model:
        conds.append(LoRARegistry.core_video_model == core_video_model)
    if base_model:
        conds.append(LoRARegistry.base_model == base_model)
    if target_partition:
        conds.append(LoRARegistry.target_partition.in_([target_partition, "both"]))
    if counts is not None:  # per-tab counts: the same filters, with and without NSFW
        for flag, name in ((False, "sfw_count"), (True, "nsfw_count")):
            counts[name] = (await db.execute(select(func.count()).select_from(LoRARegistry).where(
                *conds, LoRARegistry.nsfw_flag == flag))).scalar() or 0  # noqa: E712
    if nsfw is not None:
        conds.append(LoRARegistry.nsfw_flag == nsfw)
    q = select(LoRARegistry).where(*conds)
    cq = select(func.count()).select_from(LoRARegistry).where(*conds)
    total = (await db.execute(cq)).scalar() or 0
    result = await db.execute(q.order_by(LoRARegistry.added_at.desc()).offset(skip).limit(limit))
    return list(result.scalars().all()), total


async def register_lora(db: AsyncSession, user_id: str, data: dict, user: User | None = None) -> LoRARegistry:
    from backend.face_detail import is_excluded_identity_lora

    if is_excluded_identity_lora(data.get("name"), data.get("display_name"), data.get("storage_path")):
        raise_api_error(422, "profile_limit_violation",
                        "The Krea 2 identity-edit V2 LoRA is excluded (v1.6 C13-04).")
    sha = data.get("sha256_hash")
    if sha:
        dup = await db.execute(
            select(LoRARegistry).where(LoRARegistry.sha256_hash == sha)
        )
        existing = dup.scalar_one_or_none()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"LoRA with same sha256 already exists: {existing.name}",
            )

    if user is not None:
        _apply_owner_defaults(user, data)
    data = {k: v for k, v in data.items() if v is not None}
    rating_fields = {k: data.pop(k) for k in ("content_rating", "nsfw_flag") if k in data}
    if rating_fields.get("nsfw_flag") is False:
        rating_fields.pop("nsfw_flag")  # False is the schema default (SFW); a rating or an explicit True overrides
    lora = LoRARegistry(added_by=user_id, **data)
    from backend.services.lora_media_service import apply_rating_change

    apply_rating_change(lora, rating_fields)
    db.add(lora)
    await db.flush()
    return lora


async def get_lora(db: AsyncSession, lora_id: str, user: User | None = None) -> LoRARegistry:
    result = await db.execute(
        select(LoRARegistry).where(LoRARegistry.id == lora_id, _visible(LoRARegistry, user)))
    lora = result.scalar_one_or_none()
    if lora is None:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "LoRA not found")
    return lora


async def update_lora(db: AsyncSession, lora_id: str, data: dict, user: User | None = None) -> LoRARegistry:
    lora = await get_lora(db, lora_id, user)
    if user is not None:
        _check_can_manage(user, lora, "change")
    _check_visibility_value(data.get("visibility"))
    if isinstance(data.get("description"), str):
        data["description"] = data["description"].strip()  # "" clears it on purpose; the app never refills ""
    from backend.services.lora_media_service import apply_rating_change

    apply_rating_change(lora, data)  # content_rating / nsfw_flag overrides: rating_source becomes "user"
    for key, value in data.items():
        if value is not None and hasattr(lora, key):
            setattr(lora, key, value)
    await db.flush()
    return lora


async def delete_lora(db: AsyncSession, lora_id: str, user: User | None = None) -> None:
    lora = await get_lora(db, lora_id, user)
    if user is not None:
        _check_can_manage(user, lora, "delete")
    if await _active_references(db, lora_id=lora.id):
        raise_api_error(status.HTTP_409_CONFLICT, "resource_in_use",
                        "An active project or job still references this LoRA.")
    lora.is_active = False  # Soft delete
    await db.flush()
