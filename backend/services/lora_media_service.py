"""LoRA content rating and preview image: rules for setting them, Civitai refresh, backfill.

Rating rules (owner request December 8, 2026):
- content_rating is one of PG, PG-13, R, X, XXX. nsfw_flag is derived from it: R and up is NSFW.
- The user can override. Setting a rating sets nsfw_flag from it; setting only nsfw_flag moves the rating the least
  amount needed (to R, or down to PG-13). Either way rating_source becomes "user" and Civitai refreshes leave it alone.
- Imported LoRAs (owner request December 8, 2026, replacing the example-image rule): the Civitai model card's own NSFW
  flag first (rating_source "civitai_card"), then the site it came from (civitai.red -> R, civitai.com -> PG;
  "civitai_domain"). When neither decides, or Civitai cannot be reached, the LoRA is unrated (rating_source "unknown"):
  the app shows "Needs rating" and asks for SFW or NSFW, and until then shows it as NSFW (blurred, NSFW tab).
- Character LoRAs added directly to the library (not imported, no Civitai data) keep the old default: PG / SFW.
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
    CIVITAI_SOURCES, NSFW_RATINGS, SOURCE_UNKNOWN, SOURCE_USER, RatingDecision, decide_rating,
    is_nsfw_rating, normalize_rating, pick_previews, thumbnail_url,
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


DECIDED_SOURCES = (*CIVITAI_SOURCES, SOURCE_USER)


def set_civitai_rating(lora: LoRARegistry, decision: RatingDecision) -> bool:
    """Apply a Civitai rating decision unless the user set one. True when it changed anything.

    An unrated decision (unknown) never replaces a rating that was already decided (by Civitai or the user): a Civitai
    outage does not erase what was known. It does replace the plain default on an imported LoRA."""
    if lora.rating_source == SOURCE_USER:
        return False
    if decision.rating is None:
        if lora.rating_source in CIVITAI_SOURCES:
            return False
        changed = (lora.nsfw_flag, lora.rating_source) != (True, SOURCE_UNKNOWN)
        lora.nsfw_flag, lora.rating_source = True, SOURCE_UNKNOWN  # shown as NSFW until the user chooses
        return changed
    rating = decision.rating
    changed = (lora.content_rating, lora.nsfw_flag, lora.rating_source) != (rating, is_nsfw_rating(rating),
                                                                            decision.source)
    lora.content_rating, lora.nsfw_flag, lora.rating_source = rating, is_nsfw_rating(rating), decision.source
    return changed


def mark_unrated(lora: LoRARegistry) -> bool:
    """No Civitai data at all (local import, or Civitai unreachable) and no domain: ask the user."""
    return set_civitai_rating(lora, RatingDecision(None, SOURCE_UNKNOWN))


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


def apply_civitai_meta(lora: LoRARegistry, meta: dict, client=None, fetch_preview: bool = True,
                      source_url: str | None = None) -> dict:
    """Rating and preview from a resolved Civitai version (`civitai.resolve_version`). Never raises for the preview.
    `source_url` is the URL the LoRA was imported from; its domain is the fallback when the card has no NSFW flag."""
    out = {"rating": lora.content_rating, "rating_changed": False, "preview": "kept"}
    decision = decide_rating(meta.get("model_nsfw"), meta.get("nsfw_level"), civitai.source_domain(source_url))
    out["rating_changed"] = set_civitai_rating(lora, decision)
    out["rating"] = lora.content_rating
    out["rating_source"] = lora.rating_source
    lora.civitai_version_id = meta.get("version_id") or lora.civitai_version_id
    file_ok = bool(lora.preview_path) and Path(lora.preview_path).is_file()
    if fetch_preview and lora.preview_source != "upload" and not file_ok:
        # An unrated LoRA is shown as NSFW, so any example is fine (it is blurred); otherwise match the rating.
        want = lora.content_rating if lora.rating_source != SOURCE_UNKNOWN else "XXX"
        data = fetch_civitai_preview(meta.get("images") or [], want, client)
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


async def _import_rows(db: AsyncSession, lora: LoRARegistry) -> list[ModelImport]:
    return list((await db.execute(select(ModelImport).where(ModelImport.lora_id == lora.id)
                                 .order_by(ModelImport.created_at.desc()))).scalars().all())


async def _version_id_for(db: AsyncSession, lora: LoRARegistry) -> str | None:
    if lora.civitai_version_id:
        return lora.civitai_version_id
    for imp in await _import_rows(db, lora):
        if imp.civitai_version_id:
            return imp.civitai_version_id
    return None


async def source_url_for(db: AsyncSession, lora: LoRARegistry) -> str | None:
    """The URL the LoRA was imported from: its own source_url, else the import's. Recorded on the LoRA when found."""
    if lora.source_url:
        return lora.source_url
    for imp in await _import_rows(db, lora):
        if imp.source_url:
            lora.source_url = imp.source_url
            return imp.source_url
    return None


def _apply_domain_or_unrated(lora: LoRARegistry, source_url: str | None, civitai_failed: bool = False) -> dict:
    """No card data: the source domain decides, else unrated. `civitai_failed`: the Civitai call failed, so the LoRA
    is unrated even if its URL names a domain (owner request: an API failure does not silently decide)."""
    decision = decide_rating(None, None, civitai.source_domain(source_url), civitai_reachable=not civitai_failed)
    changed = set_civitai_rating(lora, decision)
    return {"rating": lora.content_rating, "rating_source": lora.rating_source, "rating_changed": changed}


async def refresh_from_civitai(db: AsyncSession, lora: LoRARegistry, user_id: str | None = None,
                               force_preview: bool = False) -> dict:
    """Re-read the LoRA's Civitai page for its rating and preview. The API key comes from the environment / secrets
    store and is never returned or logged. When Civitai cannot be read, the LoRA is
    marked unrated (unless it already had a decided rating)."""
    from backend import secrets_store

    source_url = await source_url_for(db, lora)
    if not lora.civitai_id and not lora.civitai_version_id:
        return {"id": lora.id, "status": "skipped", "reason": "not from Civitai"}
    key, _ = secrets_store.resolve("CIVITAI_API_KEY", user_id)
    version_id = await _version_id_for(db, lora)
    try:
        meta = await asyncio.to_thread(_fetch_meta, lora.civitai_id, version_id, key)
    except civitai.CivitaiError as exc:
        result = _apply_domain_or_unrated(lora, source_url, civitai_failed=True)
        await db.flush()
        return {"id": lora.id, "status": "failed", "reason": exc.error_code, **result}
    if force_preview and lora.preview_source == "civitai":
        clear_preview(lora)
    result = await asyncio.to_thread(apply_civitai_meta, lora, meta, None, True, source_url)
    await db.flush()
    return {"id": lora.id, "status": "ok", **result}


async def backfill_civitai(db: AsyncSession, user_id: str | None = None, force: bool = False) -> list[dict]:
    """Refresh Civitai LoRAs whose rating is not from the current Civitai rules (card / domain) or that have no preview.
    Idempotent: a LoRA rated by the card, the domain or the user, with a preview, is skipped unless `force`. Also
    covers imported LoRAs that are not from Civitai (their source domain decides, else they are marked unrated)."""
    imported = select(ModelImport.lora_id).where(ModelImport.lora_id.is_not(None))
    rows = (await db.execute(select(LoRARegistry).where(
        LoRARegistry.is_active == True,  # noqa: E712
        (LoRARegistry.civitai_id.is_not(None)) | (LoRARegistry.id.in_(imported))))).scalars().all()
    results = []
    for lora in rows:
        file_ok = bool(lora.preview_path) and Path(lora.preview_path).is_file()
        current = lora.rating_source in ("civitai_card", "civitai_domain", "user")
        done = current and (file_ok or lora.preview_source == "upload" or not lora.civitai_id)
        if done and not force:
            results.append({"id": lora.id, "status": "skipped", "reason": "already complete"})
            continue
        if not lora.civitai_id and not lora.civitai_version_id:
            source_url = await source_url_for(db, lora)
            results.append({"id": lora.id, "status": "ok", **_apply_domain_or_unrated(lora, source_url)})
            continue
        results.append(await refresh_from_civitai(db, lora, user_id, force_preview=force))
    return results
