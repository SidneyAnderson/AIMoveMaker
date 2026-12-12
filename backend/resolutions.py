"""Per-model resolution whitelists (PRD addendum v1.6 Section C6).

A model is offered only at sizes its vendor documents or trained it on. 1344x768 is H3's trained 16:9
canvas. It was measured on the RTX 5090 on December 7, 2026 for every C6-07 case (FL2VA; Ref2VA with one,
two, four and six references; a 22-frame-overlap continuation; Ref2VA with three LoRAs), all under the 28.8 GB
line with C16-07 transformer block streaming, so it is the one verified size. The other sizes are unmeasured.
"""
from __future__ import annotations

from typing import Iterable

# Withdrawn by v1.6 C6-06 / C13. Not offered. Existing media at these sizes is flagged, not rewritten.
WITHDRAWN_SIZES = ((1024, 576), (768, 448))
H3_TRAINED_SIZE = (1344, 768)
# C6-07 measured on MesaAI (RTX 5090), December 7, 2026: PRD/results/v1.6_GPU_Test_Run_2026-12-07.md
H3_VERIFIED_SIZES = ((1344, 768),)

# (width, height, aspect, source)
_H3_ROWS = (
    (1344, 768, "16:9", "Diffusers MiniMax-H3 trained 1344x768; model card 768p short side"),
    (768, 1344, "9:16", "resolve_canvas_size short edge 768"),
    (1024, 768, "4:3", "resolve_canvas_size short edge 768"),
    (768, 1024, "3:4", "resolve_canvas_size short edge 768"),
    (768, 768, "1:1", "resolve_canvas_size short edge 768"),
    (1536, 672, "21:9", "resolve_canvas_size short edge 768, area cap 768x1344"),
)

_FLUX = (
    (1344, 768), (768, 1344), (1024, 768), (768, 1024), (768, 768), (1024, 1024),
)
_KREA = (
    (1024, 1024), (1536, 864), (864, 1536), (1344, 1008), (1008, 1344),
    (2048, 1152), (1152, 2048), (2048, 2048), (1792, 784),
)
_Z_IMAGE = (
    (1024, 1024), (1152, 896), (896, 1152), (1152, 864), (864, 1152), (1248, 832), (832, 1248),
    (1280, 720), (720, 1280), (1344, 576), (576, 1344),
    (1280, 1280), (1440, 1120), (1120, 1440), (1472, 1104), (1104, 1472), (1536, 1024), (1024, 1536),
    (1536, 864), (864, 1536), (1680, 720), (720, 1680),
    (1536, 1536), (1728, 1344), (1344, 1728), (1728, 1296), (1296, 1728), (1872, 1248), (1248, 1872),
    (2048, 1152), (1152, 2048), (2016, 864), (864, 2016),
)
_KLEIN = (
    (1024, 1024), (1184, 880), (880, 1184), (1248, 832), (832, 1248), (1360, 768), (768, 1360),
)
_H3_IMAGE = (
    (4096, 4096), (4736, 3552), (3552, 4736), (5024, 3360), (3360, 5024),
    (5472, 3072), (3072, 5472), (6272, 2688),
)

# machine_key -> sizes. minimax_h3 is the video profile, not an image row.
_TABLES: dict[str, tuple[tuple[int, int], ...]] = {
    "minimax_h3": tuple((w, h) for w, h, _a, _s in _H3_ROWS),
    "flux1_dev": _FLUX,
    "krea_2_turbo": _KREA,
    "krea_2_raw": (),  # training only, at most 1024x1024; not a generator
    "z_image_turbo": _Z_IMAGE,
    "flux_3_image_klein": _KLEIN,
    "flux_3_image_klein_base": _KLEIN,
    "minimax_h3_image": _H3_IMAGE,
}

_SOURCES = {
    "flux1_dev": "BFL FLUX.1 [dev] API range, multiples of 32; Producer 1344x768",
    "krea_2_turbo": "Krea reference README, area 1024 to 2048, multiples of 16",
    "krea_2_raw": "Training only, at most 1024x1024",
    "z_image_turbo": "Tongyi-MAI/Z-Image-Turbo Space RES_CHOICES",
    "flux_3_image_klein": "BFL Klein reference demo SIZES, about 1 MP",
    "flux_3_image_klein_base": "BFL Klein reference demo SIZES, about 1 MP",
    "minimax_h3_image": ("MiniMaxAI/MiniMax-H3-Image model card, Sizes table: common 16 MP sizes, working range about "
                         "4 to 20 MP. VRAM pending the Phase 0 run of the NVFP4 runtime (phase0/h3_image_fit.py)"),
}

ASPECT_TOLERANCE = 0.03


def h3_legal_resolutions() -> list[dict]:
    """WorkflowProfile.legal_resolutions for h3_default. Only 1344x768 is VRAM-verified (C6-07)."""
    rows = []
    for width, height, aspect, source in _H3_ROWS:
        rows.append({
            "width": width, "height": height, "aspect": aspect,
            "megapixels": round(width * height / 1e6, 2),
            "label": f"{width}x{height} ({aspect})",
            "stage": "native", "source": source,
            "is_verified": (width, height) in H3_VERIFIED_SIZES,
            "is_default": (width, height) == H3_TRAINED_SIZE,
        })
    return rows


def whitelist(machine_key: str) -> list[tuple[int, int]]:
    return list(_TABLES.get(machine_key, ()))


def allowed_resolutions(machine_key: str) -> list[dict]:
    """ModelRegistry.allowed_resolutions entries."""
    if machine_key == "minimax_h3":
        return h3_legal_resolutions()
    source = _SOURCES.get(machine_key, "")
    return [{"width": w, "height": h, "aspect": _aspect_label(w, h), "source": source}
            for w, h in whitelist(machine_key)]


def size_allowed(machine_key: str, width: int, height: int) -> bool:
    return (int(width), int(height)) in _TABLES.get(machine_key, ())


def allowed_labels(machine_key: str) -> list[str]:
    return [f"{w}x{h}" for w, h in whitelist(machine_key)]


def _aspect_label(width: int, height: int) -> str:
    return f"{width}:{height}"


def same_aspect(width: int, height: int, canvas_w: int, canvas_h: int, tolerance: float = ASPECT_TOLERANCE) -> bool:
    if height <= 0 or canvas_h <= 0:
        return False
    return abs((width / height) - (canvas_w / canvas_h)) / (canvas_w / canvas_h) <= tolerance


def map_still_to_canvas(machine_key: str, canvas_w: int, canvas_h: int) -> dict | None:
    """How a still meets an H3 canvas (C6-05).

    Exact whitelist match first. Otherwise the smallest same-aspect (within 3%) whitelisted size that
    is at least the canvas in both dimensions, then a center cover-crop and a LANCZOS downscale.
    Never upscale. None means the model is not offered for this canvas.
    """
    sizes = whitelist(machine_key)
    if not sizes or canvas_w < 1 or canvas_h < 1:
        return None
    if (canvas_w, canvas_h) in sizes:
        return {"generate_width": canvas_w, "generate_height": canvas_h, "resize": None}
    candidates = [(w * h, w, h) for w, h in sizes
                  if w >= canvas_w and h >= canvas_h and same_aspect(w, h, canvas_w, canvas_h)]
    if not candidates:
        return None
    _area, width, height = min(candidates)
    return {
        "generate_width": width,
        "generate_height": height,
        "resize": {
            "source_width": width, "source_height": height,
            "canvas_width": canvas_w, "canvas_height": canvas_h,
            "method": "center_cover_crop_lanczos_downscale",
            "upscale": False,
        },
    }


def model_offered_for_canvas(machine_key: str, canvas_w: int, canvas_h: int) -> bool:
    return map_still_to_canvas(machine_key, canvas_w, canvas_h) is not None


def resolve_requested_size(machine_key: str, width: int, height: int, canvas_w: int, canvas_h: int) -> dict:
    """Accept a whitelisted size, or the project canvas when a documented mapping exists.

    Anything else is a resolution_not_supported error payload (the caller raises).
    """
    width, height = int(width), int(height)
    if size_allowed(machine_key, width, height):
        mapped = map_still_to_canvas(machine_key, canvas_w, canvas_h) if (width, height) != (canvas_w, canvas_h) else None
        resize = None
        if (width, height) != (canvas_w, canvas_h) and mapped and mapped.get("resize") \
                and (mapped["generate_width"], mapped["generate_height"]) == (width, height):
            resize = mapped["resize"]
        return {"width": width, "height": height, "generate_width": width, "generate_height": height,
                "resize": resize, "error": None}
    if (width, height) == (canvas_w, canvas_h):
        mapped = map_still_to_canvas(machine_key, canvas_w, canvas_h)
        if mapped:
            return {"width": canvas_w, "height": canvas_h, **mapped, "error": None}
    return {"width": width, "height": height, "error": "resolution_not_supported",
            "allowed": allowed_labels(machine_key)}


def apply_center_downscale(image, canvas_w: int, canvas_h: int):
    """Center cover-crop to the canvas aspect, then LANCZOS-downscale. Refuses an upscale."""
    from PIL import Image

    src_w, src_h = image.size
    if src_w < canvas_w or src_h < canvas_h:
        raise ValueError(
            f"Refusing to upscale {src_w}x{src_h} to {canvas_w}x{canvas_h}. Stills are only cropped or downscaled.")
    target = canvas_w / canvas_h
    src = src_w / src_h
    if src > target + 1e-6:
        new_w = int(round(src_h * target))
        left = max(0, (src_w - new_w) // 2)
        image = image.crop((left, 0, left + new_w, src_h))
    elif src < target - 1e-6:
        new_h = int(round(src_w / target))
        top = max(0, (src_h - new_h) // 2)
        image = image.crop((0, top, src_w, top + new_h))
    if image.size != (canvas_w, canvas_h):
        resample = getattr(Image, "Resampling", Image).LANCZOS
        image = image.resize((canvas_w, canvas_h), resample)
    return image


def is_withdrawn(width: int | None, height: int | None) -> bool:
    return (width, height) in WITHDRAWN_SIZES


def iter_pairs(rows: Iterable[tuple[int, int]]) -> list[str]:
    return [f"{w}x{h}" for w, h in rows]
