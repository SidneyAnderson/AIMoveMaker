"""Shot <-> keyframe link and shot characters (dev-complete audit P0 items 2 and 3, December 7, 2026).

A shot (video clip) may name the storyboard keyframe it is made from. The link is kept in clip.params["keyframe_id"]
(no schema migration), and the keyframe's selected still becomes the shot's first frame (the approved still, Picture 1
of a multi-character Ref2VA shot). The shot's characters default to the keyframe's characters and are stored on
clip.character_ids, which the render job reads (PR #27: two or more characters route to Ref2VA keep_consistent).
"""
from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.models.character import Character
from backend.models.keyframe import Keyframe
from backend.models.storyboard import Storyboard

MULTI_CHARACTER_ROUTES = ("ref2va", "fl2va")


async def validate_character_ids(db: AsyncSession, character_ids: list | None) -> list[str] | None:
    """Every id must name a character. Order is kept; duplicates are dropped."""
    if character_ids is None:
        return None
    out: list[str] = []
    for cid in character_ids:
        if not isinstance(cid, str) or not cid:
            raise_api_error(422, "unknown_character", "Character ids must be strings.", {"character_id": cid})
        if cid in out:
            continue
        if await db.get(Character, cid) is None:
            raise_api_error(422, "unknown_character", "That character does not exist.", {"character_id": cid})
        out.append(cid)
    return out


async def load_project_keyframe(db: AsyncSession, project_id: str, keyframe_id: str) -> Keyframe:
    keyframe = await db.get(Keyframe, keyframe_id)
    storyboard = await db.get(Storyboard, keyframe.storyboard_id) if keyframe else None
    if keyframe is None or storyboard is None or storyboard.project_id != project_id:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Keyframe not found in this project.",
                        {"keyframe_id": keyframe_id})
    return keyframe


async def apply_shot_links(db: AsyncSession, project_id: str, data: dict, existing_params: dict | None = None,
                           existing_character_ids: list | None = None) -> dict:
    """Resolve keyframe_id, character_ids and multi_character_route on a clip create or update body.

    Returns the body with keyframe_id and multi_character_route folded into params. Explicit fields win over the
    keyframe's values. An empty keyframe_id ("") unlinks the shot.
    """
    params = dict(existing_params or {})
    params_changed = False
    if "params" in data and data["params"] is not None:
        params.update(data["params"])
        params_changed = True

    if "character_ids" in data and data["character_ids"] is not None:
        data["character_ids"] = await validate_character_ids(db, data["character_ids"])

    if "multi_character_route" in data:
        route = data.pop("multi_character_route")
        if route in (None, "", "default", "ref2va"):
            params.pop("multi_character_route", None)
        elif route in MULTI_CHARACTER_ROUTES:
            params["multi_character_route"] = route
        else:
            raise_api_error(422, "invalid_multi_character_route",
                            "multi_character_route must be ref2va (the default) or fl2va.", {"value": route})
        params_changed = True

    if "keyframe_id" in data:
        keyframe_id = data.pop("keyframe_id")
        if keyframe_id:
            keyframe = await load_project_keyframe(db, project_id, keyframe_id)
            params["keyframe_id"] = keyframe.id
            if not data.get("first_frame_asset_id") and keyframe.selected_asset_id:
                data["first_frame_asset_id"] = keyframe.selected_asset_id
            if data.get("character_ids") is None and not existing_character_ids and keyframe.character_ids:
                data["character_ids"] = list(keyframe.character_ids)
            if not data.get("positive_prompt") and keyframe.positive_prompt and existing_params is None:
                data["positive_prompt"] = keyframe.positive_prompt
        elif keyframe_id is not None or "keyframe_id" in params:
            params.pop("keyframe_id", None)
        params_changed = True

    if params_changed:
        data["params"] = params
    return data


def shot_link_fields(clip) -> dict:
    """Response fields derived from params: the linked keyframe and the multi-character route override."""
    params = clip.params or {}
    return {"keyframe_id": params.get("keyframe_id"),
            "multi_character_route": params.get("multi_character_route") or "ref2va"}
