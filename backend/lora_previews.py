"""LoRA preview images: stored under STORAGE_BASE_PATH/lora_previews, served by GET /loras/{id}/preview.

A preview comes from Civitai (the version's example image whose level matches the LoRA's rating) or from an upload in
the app. Replacing or removing one deletes the old file. The files are never the LoRA weights and the API never
returns their path.
"""
from __future__ import annotations

from pathlib import Path

from backend.config import get_settings

MAX_BYTES = 8 * 1024 * 1024
_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}


def previews_dir() -> Path:
    return Path(get_settings().STORAGE_BASE_PATH).expanduser() / "lora_previews"


def sniff_media_type(data: bytes) -> str | None:
    """Media type from the file's own bytes (never from a client-supplied name or header)."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return None


def save_preview(lora_id: str, data: bytes) -> tuple[str, str]:
    """Write the image, returning (path, media type). Raises ValueError for non-images or oversize files."""
    media = sniff_media_type(data)
    if media is None:
        raise ValueError("That file is not a JPEG, PNG, WebP or GIF image.")
    if len(data) > MAX_BYTES:
        raise ValueError("The image is larger than 8 MB.")
    folder = previews_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob(f"{lora_id}.*"):
        old.unlink(missing_ok=True)
    path = folder / f"{lora_id}{_EXT[media]}"
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    return str(path), media


def remove_preview(path: str | None) -> None:
    if path:
        Path(path).unlink(missing_ok=True)
