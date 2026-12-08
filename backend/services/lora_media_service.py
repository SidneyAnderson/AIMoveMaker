"""LoRA content rating and preview image: rules for setting them, Civitai refresh, backfill.

Rating rules (owner request December 8, 2026):
- content_rating is one of PG, PG-13, R, X, XXX. nsfw_flag is derived from it: R and up is NSFW.
- The user can override. Setting a rating sets nsfw_flag from it; setting only nsfw_flag moves the rating the least
  amount needed (to R, or down to PG-13). Either way rating_source becomes "user" and Civitai refreshes leave it alone.
- Character LoRAs (FLUX FRIENDS, user-trained) have no Civitai data: they stay PG / SFW until the user marks them.
- A preview from the user (preview_source "upload") is never replaced by Civitai.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.integrations import civitai
from backend.lora_previews import remove_preview, save_preview
from backend.lora_rating import (
    DEFAULT_RATING, NSFW_RATINGS, is_nsfw_rating, normalize_rating, pick_previews, rating_from_civitai, thumbnail_url,
)
from backend.models.lora_registry import LoRARegistry
from backend.models.model_import import ModelImport


def apply_rating_change(lora: LoRARegistry, data: dict) -> None:
    """Handle `content_rating` / `nsfw_flag` in an update or create. Mutates `lora` and removes both from `data`."""
    has_rating, has_flag = "content_rating" in data, "nsfw_flag" in data
    rating = data.pop("content_rating", None)
    flag = data.pop("nsfw_flag", None)
    if rating is not None:
        norm = normalize_rating(rating)
        if norm is None:
            raise_api_error(422, "profile_limit_violation",
                            "content_rating must be one of PG, PG-13, R, X or XXX (Adult is X).")
        lora.content_rating = norm
        lora.nsfw_flag = norm in NSFW_RATINGS
        lora.rating_source = "user"
    if flag is not None and (has_flag or not has_rating):
        flag = bool(flag)
        if rating is None:
            if flag and lora.content_rating not in NSFW_RATINGS:
                lora.content_rating = "R"
            elif not flag and lora.content_rating in NSFW_RATINGS:
                lora.content_rating = "PG-13"
        lora.nsfw_flag = flag
        lora.rating_source = "user"


def set_civitai_rating(lora: LoRARegistry, rating: str) -> bool:
    """Apply a Civitai-derived rating unless the user set one. True when it changed anything."""
    if lora.rating_source == "user":
        return False
    changed = (lora.content_rating, lora.nsfw_flag, lora.rating_source) != (rating, is_nsfw_rating(rating), "civitai")
    lora.content_rating, lora.nsfw_flag, lora.rating_source = rating, is_nsfw_rating(rating), "civitai"
    return changed


def store_preview(lora: LoRARegistry, data: bytes, source: str) -> None:
    path, media = save_preview(lora.id, data)
    if lora.preview_path and lora.preview_path != path:
        remove_preview(lora.preview_path)
    lora.preview_path, lora.preview_source, lora.preview_media_type = path, source, media


def clear_preview(lora: LoRARegistry) -> None:
    remove_preview(lora.preview_path)
    lora.preview_path = lora.preview_source = lora.preview_media_type = None


def fetch_civitai_preview(images: list[dict], rating: str, client=None) -> bytes | None:
    """First usable still among the best candidates for `rating` (Civitai CDN converts videos to a jpeg frame)."""
    for img in pick_previews(images, rating):
        try:
            data, _ = civitai.fetch_preview(thumbnail_url(img["url"]), client)
            return data
        except Exception as exc:  # noqa: BLE001 — one bad image must not stop the next candidate
            logger.warning(f"LoRA preview candidate skipped: {type(exc).__name__}")
    return None


def apply_civitai_meta(lora: LoRARegistry, meta: dict, client=None, fetch_preview: bool = True) -> dict:
    """Rating and preview from a resolved Civitai version (`civitai.resolve_version`). Never raises for the preview."""
    out = {"rating": lora.content_rating, "rating_changed": False, "preview": "kept"}
    rating = rating_from_civitai(meta.get("model_nsfw"), meta.get("nsfw_level"), meta.get("images"))
    out["rating_changed"] = set_civitai_rating(lora, rating)
    out["rating"] = lora.content_rating
    lora.civitai_version_id = meta.get("version_id") or lora.civitai_version_id
    file_ok = bool(lora.preview_path) and Path(lora.preview_path).is_file()
    if fetch_preview and lora.preview_source != "upload" and not file_ok:
        data = fetch_civitai_preview(meta.get("images") or [], lora.content_rating, client)
        if data:
            try:
                store_preview(lora, data, "civitai")
                out["preview"] = "downloaded"
            except ValueError:
                out["preview"] = "unusable"
        else:
            out["preview"] = "none_available"
    return out


def _fetch_meta(civitai_id: str | None, version_id: str | None, api_key: str | None) -> dict:
    ref = civitai.CivitaiRef(model_id=civitai_id, version_id=version_id)
    return civitai.resolve_version(ref, api_key)


async def _version_id_for(db: AsyncSession, lora: LoRARegistry) -> str | None:
    if lora.civitai_version_id:
        return lora.civitai_version_id
    row = (await db.execute(select(ModelImport.civitai_version_id).where(
        ModelImport.lora_id == lora.id, ModelImport.civitai_version_id.is_not(None))
        .order_by(ModelImport.created_at.desc()).limit(1))).scalar_one_or_none()
    return row


async def refresh_from_civitai(db: AsyncSession, lora: LoRARegistry, user_id: str | None = None,
                               force_preview: bool = False) -> dict:
    """Re-read the LoRA's Civitai page for its rating and preview. The API key comes from the environment / secrets
    store and is never returned or logged."""
    from backend import secrets_store

    if not lora.civitai_id and not lora.civitai_version_id:
        return {"id": lora.id, "status": "skipped", "reason": "not from Civitai"}
    key, _ = secrets_store.resolve("CIVITAI_API_KEY", user_id)
    version_id = await _version_id_for(db, lora)
    try:
        meta = await asyncio.to_thread(_fetch_meta, lora.civitai_id, version_id, key)
    except civitai.CivitaiError as exc:
        return {"id": lora.id, "status": "failed", "reason": exc.error_code}
    if force_preview and lora.preview_source == "civitai":
        clear_preview(lora)
    result = await asyncio.to_thread(apply_civitai_meta, lora, meta)
    await db.flush()
    return {"id": lora.id, "status": "ok", **result}


async def backfill_civitai(db: AsyncSession, user_id: str | None = None, force: bool = False) -> list[dict]:
    """Refresh every Civitai LoRA that has no Civitai-sourced rating or no preview yet. Idempotent: a LoRA that is
    complete (rating from Civitai or the user, preview present) is skipped unless `force`."""
    rows = (await db.execute(select(LoRARegistry).where(
        LoRARegistry.is_active == True, LoRARegistry.civitai_id.is_not(None)))).scalars().all()  # noqa: E712
    results = []
    for lora in rows:
        file_ok = bool(lora.preview_path) and Path(lora.preview_path).is_file()
        done = lora.rating_source in ("civitai", "user") and (file_ok or lora.preview_source == "upload")
        if done and not force:
            results.append({"id": lora.id, "status": "skipped", "reason": "already complete"})
            continue
        results.append(await refresh_from_civitai(db, lora, user_id, force_preview=force))
    return results
