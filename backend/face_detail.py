"""Face detail pass (v1.6 Section C5).

Route B, FLUX.1 Dev inpaint with the character's keeper LoRA, is the default. Route A (Krea 2 identity
edit) stays off until Diffusers PR #14370 is in the release this app pins and the owner has compared it.
The V2 identity-edit LoRAs are not registered.

Route H (owner request, December 13, 2026) is a trial: MiniMax-H3-Image edits the face crop with the character's
portrait as a second picture, so it needs a portrait and no LoRA. It runs only when a request names it
(`route: "h3_image"`); route B stays the default until the owner compares the two.
"""
from __future__ import annotations

HEAD_GROWTH_LIMIT = 0.05
FACE_CROP_SIZE = (1024, 1024)
INPAINT_STRENGTH_DEFAULT = 0.6
INPAINT_STRENGTH_RANGE = (0.45, 0.8)
INPAINT_STEPS = 28
INPAINT_GUIDANCE = 3.5

# Route H: the crop is <Picture 1>, the character's portrait <Picture 2>. H3-Image has six fixed steps and no strength.
H3_IMAGE_FACE_STEPS = 6
H3_IMAGE_FACE_PROMPT = (
    "<Picture 1> is a close crop of a person in a film still. Redraw the face in <Picture 1> as the person in "
    "<Picture 2>: the same identity and facial features, with the expression, head angle, hair, lighting, colour "
    "and framing of <Picture 1>. Change nothing else.")
FACE_ROUTES = ("flux_inpaint", "h3_image")

# C13-04: the V2 non-commercial identity-edit LoRA stays excluded.
EXCLUDED_IDENTITY_LORA_MARKERS = ("krea2_identity_edit_v2",)


class FacePassError(Exception):
    def __init__(self, error_code: str, message: str):
        super().__init__(message)
        self.error_code = error_code
        self.message = message


def is_excluded_identity_lora(*names: str | None) -> bool:
    blob = " ".join(n or "" for n in names).lower().replace("-", "_")
    return any(marker in blob for marker in EXCLUDED_IDENTITY_LORA_MARKERS)


def head_height_change(before_px: float, after_px: float) -> float:
    if before_px <= 0:
        raise FacePassError("profile_limit_violation", "The pre-edit face height must be positive.")
    return (after_px - before_px) / before_px


def face_pass_auto_accept(before_px: float, after_px: float, limit: float = HEAD_GROWTH_LIMIT) -> bool:
    """A change of more than 5% in face height blocks auto-accept (C5-01)."""
    return abs(head_height_change(before_px, after_px)) <= limit


def krea_reference_pipeline_available() -> bool:
    """The reference-image path is Diffusers PR #14370, unreleased as of December 6, 2026.

    This build does not vendor that PR. Route A stays unavailable even if the setting is flipped,
    until a Diffusers release contains it and the owner compares outputs.
    """
    return False


def plan_face_detail(*, has_flux_keeper: bool, krea_available: bool | None = None, route: str | None = None,
                     has_portrait: bool = False) -> dict:
    """Choose the face-pass route. Route B runs unless Route A is actually available or the request names route H."""
    from backend.config import get_settings

    if route not in (None, *FACE_ROUTES):
        raise FacePassError("unknown_face_route", f"Face pass routes are {', '.join(FACE_ROUTES)}.")
    if route == "h3_image":
        if not has_portrait:
            raise FacePassError(
                "portrait_required",
                "The H3-Image face pass edits the face to match the character's portrait. Set a portrait first.")
        return {"route": "H", "pipeline": "MiniMax-H3-Image edit", "model": "minimax_h3_image",
                "width": FACE_CROP_SIZE[0], "height": FACE_CROP_SIZE[1], "steps": H3_IMAGE_FACE_STEPS,
                "guidance": None, "cfg": None, "strength": None, "krea_available": False, "trial": True,
                "auto_accept_limit": HEAD_GROWTH_LIMIT}

    flag = get_settings().FACE_PASS_KREA_AVAILABLE if krea_available is None else krea_available
    route_a = bool(flag) and krea_reference_pipeline_available()
    if route_a:
        return {"route": "A", "pipeline": "Krea2 reference (PR 14370)", "krea_available": True,
                "placement": "aligned", "steps": 10, "cfg": 1.0}
    if not has_flux_keeper:
        raise FacePassError(
            "lora_load_failed",
            "The default face pass is FLUX.1 Dev inpaint and this character has no keeper FLUX LoRA. "
            "Krea 2 identity edit stays gated until the Diffusers reference-image path is available and compared.")
    return {
        "route": "B",
        "pipeline": "FluxInpaintPipeline",
        "model": "flux1_dev",
        "width": FACE_CROP_SIZE[0],
        "height": FACE_CROP_SIZE[1],
        "steps": INPAINT_STEPS,
        "guidance": INPAINT_GUIDANCE,
        "cfg": 1.0,
        "strength": INPAINT_STRENGTH_DEFAULT,
        "strength_min": INPAINT_STRENGTH_RANGE[0],
        "strength_max": INPAINT_STRENGTH_RANGE[1],
        "krea_available": False,
        "krea_requested": bool(flag),
        "auto_accept_limit": HEAD_GROWTH_LIMIT,
    }


def _clamp_box(x: int, y: int, w: int, h: int, image_w: int, image_h: int) -> tuple[int, int, int, int]:
    x = max(0, min(x, image_w - 1))
    y = max(0, min(y, image_h - 1))
    w = max(1, min(w, image_w - x))
    h = max(1, min(h, image_h - y))
    return x, y, w, h


def crop_face(image, box: tuple[int, int, int, int], margin: float = 0.35):
    """Crop a face box with a margin and resize it to the FLUX 1024x1024 whitelist size."""
    from PIL import Image

    x, y, w, h = box
    mx, my = int(w * margin), int(h * margin)
    x, y, w, h = _clamp_box(x - mx, y - my, w + 2 * mx, h + 2 * my, image.width, image.height)
    crop = image.crop((x, y, x + w, y + h))
    resample = getattr(Image, "Resampling", Image).LANCZOS
    resized = crop.resize(FACE_CROP_SIZE, resample)
    return resized, (x, y, w, h)


def paste_feathered(base, edited_crop, dest: tuple[int, int, int, int], feather: int = 12):
    """Resize the edited crop back into dest and paste it through a feathered mask. The canvas size is unchanged."""
    from PIL import Image, ImageFilter

    x, y, w, h = dest
    resample = getattr(Image, "Resampling", Image).LANCZOS
    patch = edited_crop.resize((w, h), resample)
    mask = Image.new("L", (w, h), 0)
    inset = min(feather, w // 4, h // 4)
    inner = Image.new("L", (max(1, w - 2 * inset), max(1, h - 2 * inset)), 255)
    mask.paste(inner, (inset, inset))
    if feather > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(radius=max(1, feather // 2)))
    out = base.copy()
    out.paste(patch, (x, y), mask)
    return out


def crop_edit_paste(image, box: tuple[int, int, int, int], edit):
    """Crop, hand the 1024 crop to `edit`, paste the result back. Returns (image, pre_height).

    `edit` receives the resized crop and returns the edited crop. Head-size acceptance is separate:
    the caller measures face height before and after and calls face_pass_auto_accept.
    """
    crop, dest = crop_face(image, box)
    edited = edit(crop)
    return paste_feathered(image, edited, dest), dest[3]


FACE_PASS_MARGIN = 0.6  # head, hair and a little shoulder around the box, so FLUX sees the head it is redrawing


def face_pass_mask(box: tuple[int, int, int, int], dest: tuple[int, int, int, int], crop_size=FACE_CROP_SIZE,
                   grow: float = 0.15):
    """The redraw mask in crop space: an ellipse over the face box, grown a little. White = redraw."""
    from PIL import Image, ImageDraw

    x, y, w, h = box
    dx, dy, dw, dh = dest
    sx, sy = crop_size[0] / dw, crop_size[1] / dh
    gx, gy = w * grow, h * grow
    left, top = (x - gx - dx) * sx, (y - gy - dy) * sy
    right, bottom = (x + w + gx - dx) * sx, (y + h + gy - dy) * sy
    mask = Image.new("L", crop_size, 0)
    ImageDraw.Draw(mask).ellipse((left, top, right, bottom), fill=255)
    return mask


def paste_face(base, edited_crop, dest: tuple[int, int, int, int], mask_crop, feather: int = 3):
    """Put the redrawn face back: only the (feathered) mask region of dest changes; the canvas size is unchanged."""
    from PIL import Image, ImageFilter

    x, y, w, h = dest
    resample = getattr(Image, "Resampling", Image).LANCZOS
    patch = edited_crop.convert("RGB").resize((w, h), resample)
    mask = mask_crop.convert("L").resize((w, h), resample)
    if feather > 0:
        mask = mask.filter(ImageFilter.GaussianBlur(radius=feather))
    out = base.convert("RGB").copy()
    out.paste(patch, (x, y), mask)
    return out


def validate_face_box(box, image_w: int | None, image_h: int | None) -> tuple[int, int, int, int]:
    """[x, y, w, h] in still pixels, at least 8 px, inside the still."""
    try:
        x, y, w, h = (int(round(float(v))) for v in box)
    except (TypeError, ValueError):
        raise FacePassError("face_box_invalid", "face_box is [x, y, width, height] in pixels of the still.")
    if w < 8 or h < 8 or x < 0 or y < 0:
        raise FacePassError("face_box_invalid", "The face box must be at least 8 px and start inside the still.")
    if image_w and image_h and (x + w > image_w or y + h > image_h):
        raise FacePassError("face_box_invalid", f"The face box runs past the {image_w}x{image_h} still.")
    return x, y, w, h
