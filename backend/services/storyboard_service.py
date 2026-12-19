"""Storyboard and keyframe service."""
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.keyframe import Keyframe
from backend.models.storyboard import Storyboard


async def get_storyboard(db: AsyncSession, project_id: str) -> Storyboard:
    result = await db.execute(
        select(Storyboard).where(Storyboard.project_id == project_id)
    )
    storyboard = result.scalar_one_or_none()
    if storyboard is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Storyboard not found for this project",
        )
    return storyboard


async def reorder_keyframes(
    db: AsyncSession, project_id: str, keyframe_ids: list[str]
) -> Storyboard:
    """Atomically reorder keyframes by assigning new indices."""
    storyboard = await get_storyboard(db, project_id)
    result = await db.execute(
        select(Keyframe).where(Keyframe.storyboard_id == storyboard.id)
    )
    keyframes = {kf.id: kf for kf in result.scalars().all()}

    for idx, kf_id in enumerate(keyframe_ids):
        if kf_id not in keyframes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Keyframe {kf_id} not found in storyboard",
            )
        keyframes[kf_id].index = idx

    storyboard.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return storyboard


# ---------------------------------------------------------------------------
# Keyframes
# ---------------------------------------------------------------------------

async def list_keyframes(
    db: AsyncSession, project_id: str
) -> tuple[list[Keyframe], int]:
    storyboard = await get_storyboard(db, project_id)
    result = await db.execute(
        select(Keyframe)
        .where(Keyframe.storyboard_id == storyboard.id)
        .order_by(Keyframe.index)
    )
    keyframes = list(result.scalars().all())
    return keyframes, len(keyframes)


async def create_keyframe(
    db: AsyncSession, project_id: str, user_id: str, data: dict
) -> Keyframe:
    storyboard = await get_storyboard(db, project_id)

    # v1.4 IMG-06: default the image model from the workflow profile (with the IMG-03 fallback) when omitted;
    # honor an explicit model only if it is registered, active and passes its license and VRAM gates.
    from backend.image_registry import check_explicit_image_model, resolve_image_default
    from backend.models.project import Project

    project = await db.get(Project, project_id)
    width = data.pop("width", None)
    height = data.pop("height", None)
    allow_stack = data.pop("allow_lora_stack", False)
    character_ids = data.get("character_ids") or []
    if data.get("model_id"):
        await check_explicit_image_model(db, data["model_id"])
    else:
        from backend.services.character_service import characters_for_ids
        from backend.still_routing import FLUX_KEY, keeper_flux_lora

        characters = await characters_for_ids(db, list(character_ids))
        if any(keeper_flux_lora(c) for c in characters):
            from backend.image_registry import _row, explicit_image_ok

            flux = await _row(db, FLUX_KEY)
            if not explicit_image_ok(flux):
                from backend.api_errors import raise_api_error
                raise_api_error(409, "image_default_unavailable",
                                "This character needs FLUX.1 Dev, and that model is not active with its license recorded.")
            data["model_id"] = flux.id
        else:
            is_edit = data.get("mode") in ("i2i", "inpaint", "outpaint")
            data["model_id"] = (await resolve_image_default(db, project, is_edit=is_edit)).id
    if width and height and data.get("model_id"):
        from backend.api_errors import raise_api_error
        from backend.models.model_registry import ModelRegistry
        from backend.resolutions import resolve_requested_size

        model = await db.get(ModelRegistry, data["model_id"])
        key = model.machine_key if model and model.machine_key else ""
        if key:
            resolved = resolve_requested_size(key, int(width), int(height), project.resolution_w, project.resolution_h)
            if resolved.get("error"):
                raise_api_error(422, "resolution_not_supported",
                                f"{key} does not render at {width}x{height}.",
                                {"width": int(width), "height": int(height), "allowed": resolved["allowed"],
                                 "model": key})
            params = dict(data.get("params") or {})
            params.update(width=resolved["generate_width"], height=resolved["generate_height"],
                          resize=resolved.get("resize"), allow_lora_stack=bool(allow_stack))
            data["params"] = params

    # Determine index — append to end or insert after
    insert_after = data.pop("insert_after", None)
    data.pop("order_index", None)   # schema alias, not a model column
    data.pop("prompt", None)        # schema alias for positive_prompt
    result = await db.execute(
        select(func.max(Keyframe.index)).where(
            Keyframe.storyboard_id == storyboard.id
        )
    )
    max_index = result.scalar() or -1

    if insert_after:
        # Find the keyframe to insert after
        ref_result = await db.execute(
            select(Keyframe).where(Keyframe.id == insert_after)
        )
        ref_kf = ref_result.scalar_one_or_none()
        if ref_kf is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="insert_after keyframe not found",
            )
        new_index = ref_kf.index + 1
        # Shift subsequent keyframes
        subsequent = await db.execute(
            select(Keyframe).where(
                Keyframe.storyboard_id == storyboard.id,
                Keyframe.index >= new_index,
            )
        )
        for kf in subsequent.scalars().all():
            kf.index += 1
    else:
        new_index = max_index + 1

    keyframe = Keyframe(
        storyboard_id=storyboard.id,
        index=new_index,
        created_by=user_id,
        **data,
    )
    db.add(keyframe)
    storyboard.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return keyframe


async def get_keyframe(db: AsyncSession, keyframe_id: str) -> Keyframe:
    result = await db.execute(select(Keyframe).where(Keyframe.id == keyframe_id))
    keyframe = result.scalar_one_or_none()
    if keyframe is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Keyframe not found"
        )
    return keyframe


async def _reroute_for_characters(db: AsyncSession, keyframe: Keyframe, character_ids: list[str]) -> str | None:
    """The still model after the character picker changed: FLUX.1 Dev for a keeper character LoRA, else the C15
    plain-T2I default when the keyframe was on FLUX only because of its characters."""
    from backend.image_registry import _row, explicit_image_ok, resolve_image_default
    from backend.models.project import Project
    from backend.models.storyboard import Storyboard
    from backend.services.character_service import characters_for_ids
    from backend.still_routing import FLUX_KEY, keeper_flux_lora

    characters = await characters_for_ids(db, list(character_ids))
    flux = await _row(db, FLUX_KEY)
    if any(keeper_flux_lora(c) for c in characters):
        if not explicit_image_ok(flux):
            from backend.api_errors import raise_api_error
            raise_api_error(409, "image_default_unavailable",
                            "This character needs FLUX.1 Dev, and that model is not active with its license recorded.")
        return flux.id
    if flux is not None and keyframe.model_id == flux.id:
        storyboard = await db.get(Storyboard, keyframe.storyboard_id)
        project = await db.get(Project, storyboard.project_id) if storyboard else None
        try:
            return (await resolve_image_default(db, project, is_edit=False)).id
        except Exception:  # no plain-T2I model enabled: keep the current model; the job reports it
            return None
    return None


async def _drop_size_the_new_model_cannot_render(db: AsyncSession, keyframe: Keyframe, data: dict) -> None:
    """A keyframe that changes model keeps its saved render size only when the new model renders it (v1.6 C6).
    Otherwise the size is dropped, so the next job maps the project canvas to the new model's whitelist. Without
    this, picking a LoRA character on an H3-Image keyframe (5472x3072) sent FLUX a size it refuses."""
    from backend.models.model_registry import ModelRegistry
    from backend.resolutions import size_allowed, whitelist

    model = await db.get(ModelRegistry, data["model_id"])
    key = model.machine_key if model and model.machine_key else ""
    params = dict(data["params"] if data.get("params") is not None else (keyframe.params or {}))
    width, height = params.get("width"), params.get("height")
    if not key or not whitelist(key) or not (width and height) or size_allowed(key, int(width), int(height)):
        return
    for name in ("width", "height", "resize"):
        params.pop(name, None)
    data["params"] = params


async def update_keyframe(db: AsyncSession, keyframe_id: str, data: dict) -> Keyframe:
    keyframe = await get_keyframe(db, keyframe_id)
    if data.get("character_ids") is not None:
        from backend.services.shot_link_service import validate_character_ids

        data["character_ids"] = await validate_character_ids(db, data["character_ids"])
        if not data.get("model_id"):
            model_id = await _reroute_for_characters(db, keyframe, data["character_ids"])
            if model_id:
                data["model_id"] = model_id
    if data.get("model_id") and data["model_id"] != keyframe.model_id:
        await _drop_size_the_new_model_cannot_render(db, keyframe, data)
    for key, value in data.items():
        if value is not None and hasattr(keyframe, key):
            setattr(keyframe, key, value)
    await db.flush()
    return keyframe


async def delete_keyframe(db: AsyncSession, project_id: str, keyframe_id: str) -> None:
    keyframe = await get_keyframe(db, keyframe_id)
    storyboard = await get_storyboard(db, project_id)

    deleted_index = keyframe.index
    await db.delete(keyframe)

    # Re-index subsequent keyframes
    result = await db.execute(
        select(Keyframe).where(
            Keyframe.storyboard_id == storyboard.id,
            Keyframe.index > deleted_index,
        )
    )
    for kf in result.scalars().all():
        kf.index -= 1

    storyboard.updated_at = datetime.now(timezone.utc)
    await db.flush()
