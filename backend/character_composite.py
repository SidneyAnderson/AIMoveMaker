"""Character composite: put a main character into a still at full LoRA likeness (owner request, December 19, 2026).

A face pass redraws a face on top of someone else's head, so its likeness is capped by the person underneath (a
profile, the wrong hairline, the wrong build). The composite instead separates the person from the scene:

1. FLUX.1 Dev renders the character alone with their keeper LoRA, framed like the box they will fill.
2. SAM 3.1 cuts that person out of the solo render, and (by default) finds the person already standing in the box.
3. Clean plate: one FLUX inpaint with no LoRA paints the old person out at full strength. (The first version blended
   the leftovers with the LoRA at 0.7 and redrew the old head beside the new one, December 19.)
4. The cutout (mirrored when `flip` is set, since FLUX often ignores which way a person should face) is scaled into
   the box, its colour is matched to the old person's (who was lit by the scene), and it is laid over the clean plate.
5. One FLUX inpaint with the same LoRA redraws a thin band around the new silhouette. The new person's interior,
   face included, is kept pixel for pixel from the solo render, so the LoRA likeness survives the blend.

SAM 3.1 lives in the audio venv, so the worker runs it as a subprocess (the same pattern as RelayVSR in
`.venvs/upscale`). Everything here is pure PIL / numpy except `run_sam_mask`, which takes an injectable runner.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from backend.resolutions import whitelist

FLUX_KEY = "flux1_dev"
BLEND_STRENGTH_DEFAULT = 0.75
PLATE_GROW_PX = 8          # the clean plate paints a little past the old person so no outline is left
PLATE_PROMPT = ("The same room with nobody standing there: the walls, furniture, floor and lighting continue "
                "seamlessly behind, empty. Real photograph.")
BLEND_STRENGTH_RANGE = (0.5, 1.0)
BAND_PX_DEFAULT = 6        # edge band, in still pixels, that the blend may redraw around the new silhouette
OLD_GROW_PX = 4            # the old person's mask grows by this much so no outline is left behind
BLEND_MARGIN = 0.12        # context around the blend region, as a share of its size
COLOUR_MATCH_DEFAULT = 0.6  # 0 keeps the solo render's colour, 1 takes the old person's mean and spread
SOLO_SUFFIX = ("Only this one person in the frame, no other people. Plain smooth mid-grey studio backdrop. "
               "Real photograph, natural skin texture, sharp focus on the face.")
SAM_TIMEOUT_S = 600
_REPO = Path(__file__).resolve().parents[1]


class CompositeError(Exception):
    def __init__(self, error_code: str, message: str):
        super().__init__(message)
        self.error_code = error_code
        self.message = message


# --- planning (API side) -------------------------------------------------------------------------------------------
def validate_person_box(box, image_w: int | None, image_h: int | None) -> tuple[int, int, int, int]:
    """[x, y, w, h] in still pixels: at least 32 px each way and starting inside the still."""
    try:
        x, y, w, h = (int(round(float(v))) for v in box)
    except (TypeError, ValueError):
        raise CompositeError("person_box_invalid", "person_box is [x, y, width, height] in pixels of the still.")
    if w < 32 or h < 32 or x < 0 or y < 0:
        raise CompositeError("person_box_invalid", "The person box must be at least 32 px and start inside the still.")
    if image_w and image_h:
        if x >= image_w or y >= image_h:
            raise CompositeError("person_box_invalid", "The person box starts outside the still.")
        w, h = min(w, image_w - x), min(h, image_h - y)
    return x, y, w, h


MAX_REMOVE_BOXES = 4


def validate_remove_boxes(boxes, image_w: int | None, image_h: int | None) -> list[tuple[int, int, int, int]]:
    """Extra boxes over parts of the old person that reach outside person_box (an arm on someone's chest, a hand on
    a wheel). Each is checked like person_box; SAM cuts what is in it and the clean plate paints it out."""
    if not boxes:
        return []
    if not isinstance(boxes, (list, tuple)) or len(boxes) > MAX_REMOVE_BOXES:
        raise CompositeError("remove_boxes_invalid", f"remove_boxes is a list of up to {MAX_REMOVE_BOXES} "
                             "[x, y, width, height] boxes.")
    try:
        return [validate_person_box(b, image_w, image_h) for b in boxes]
    except CompositeError as exc:
        raise CompositeError("remove_boxes_invalid", exc.message.replace("person box", "remove box"))


def union(masks):
    """Pixelwise maximum of L masks the same size; None when there are none."""
    from PIL import ImageChops

    out = None
    for m in masks:
        out = m if out is None else ImageChops.lighter(out, m)
    return out


def solo_size_for(width: float, height: float) -> tuple[int, int]:
    """The FLUX whitelist size (v1.6 C6) whose aspect is closest to the box, so the solo person fills it."""
    target = width / height
    return min(whitelist(FLUX_KEY), key=lambda s: (abs(s[0] / s[1] - target), -(s[0] * s[1])))


def solo_prompt(trigger: str, prompt: str) -> str:
    body = f"{prompt.strip().rstrip('.')}. {SOLO_SUFFIX}"
    return f"{trigger}, {body}" if trigger else body


def blend_prompt(trigger: str, prompt: str) -> str:
    body = (f"{prompt.strip().rstrip('.')}, standing naturally in the scene, the same light and colour as the room "
            "around them, clean natural edges. Real photograph.")
    return f"{trigger}, {body}" if trigger else body


# --- geometry and pixels (worker side) -----------------------------------------------------------------------------
def mask_bbox(mask) -> tuple[int, int, int, int] | None:
    """Bounding box (x, y, w, h) of the white pixels of an L mask, or None when it is empty."""
    bb = mask.convert("L").point(lambda v: 255 if v >= 128 else 0).getbbox()
    if bb is None:
        return None
    return bb[0], bb[1], bb[2] - bb[0], bb[3] - bb[1]


def placement(person_bbox: tuple[int, int, int, int], box: tuple[int, int, int, int],
              plate_size: tuple[int, int]) -> dict:
    """Scale and offset that put the solo person's bounding box into the target box.

    The person's height fills the box height (a box is drawn from the top of the head down). When the box reaches
    the bottom edge of the still the person continues out of frame, so the feet side is anchored to the bottom edge;
    otherwise the head is anchored to the box top. The person is centred horizontally on the box.
    """
    px, py, pw, ph = person_bbox
    x, y, w, h = box
    scale = h / ph
    if pw * scale > w * 1.6:  # a very wide pose (arms out) would spill far outside the box: fit the width instead
        scale = (w * 1.6) / pw
    touches_bottom = y + h >= plate_size[1] - 2
    left = x + w / 2 - (px + pw / 2) * scale
    top = (y + h - (py + ph) * scale) if touches_bottom else (y - py * scale)
    return {"scale": scale, "left": int(round(left)), "top": int(round(top)), "anchor": "bottom" if touches_bottom else "top"}


def place_person(solo, solo_mask, place: dict, plate_size: tuple[int, int]):
    """The solo render and its mask scaled and positioned on a transparent canvas the size of the still."""
    from PIL import Image

    resample = getattr(Image, "Resampling", Image).LANCZOS
    size = (max(1, int(round(solo.width * place["scale"]))), max(1, int(round(solo.height * place["scale"]))))
    rgb = Image.new("RGB", plate_size, (0, 0, 0))
    alpha = Image.new("L", plate_size, 0)
    rgb.paste(solo.convert("RGB").resize(size, resample), (place["left"], place["top"]))
    alpha.paste(solo_mask.convert("L").resize(size, resample), (place["left"], place["top"]))
    return rgb, alpha


def match_colour(rgb, alpha, reference, reference_mask, amount: float = COLOUR_MATCH_DEFAULT):
    """Move the person's per-channel mean and spread toward the reference pixels (the old person, lit by the scene).

    `amount` 0 leaves the colour alone; 1 matches fully. Only pixels under `alpha` are used and changed."""
    import numpy as np
    from PIL import Image

    if amount <= 0:
        return rgb
    src = np.asarray(rgb.convert("RGB"), dtype=np.float32)
    ref = np.asarray(reference.convert("RGB"), dtype=np.float32)
    a = np.asarray(alpha.convert("L")) >= 128
    r = np.asarray(reference_mask.convert("L")) >= 128
    if a.sum() < 64 or r.sum() < 64:
        return rgb
    out = src.copy()
    for c in range(3):
        s_mean, s_std = src[..., c][a].mean(), src[..., c][a].std() + 1e-3
        r_mean, r_std = ref[..., c][r].mean(), ref[..., c][r].std() + 1e-3
        matched = (src[..., c] - s_mean) * (r_std / s_std) + r_mean
        out[..., c] = np.where(a, src[..., c] * (1 - amount) + matched * amount, src[..., c])
    return Image.fromarray(np.clip(out, 0, 255).astype("uint8"))


def grow(mask, px: int):
    """A 0/255 mask grown by `px` pixels."""
    from PIL import ImageFilter

    m = mask.convert("L").point(lambda v: 255 if v >= 128 else 0)
    return m.filter(ImageFilter.MaxFilter(2 * px + 1)) if px > 0 else m


def blend_mask(new_alpha, old_mask=None, band_px: int = BAND_PX_DEFAULT, old_grow_px: int = OLD_GROW_PX):
    """What the blend inpaint may redraw: the old person's leftovers plus a band around the new silhouette.

    The new person's interior (eroded by `band_px`) is always black here, so the face and body from the solo
    render are kept exactly."""
    from PIL import Image, ImageChops, ImageFilter

    new = new_alpha.convert("L").point(lambda v: 255 if v >= 128 else 0)
    k = 2 * max(1, band_px) + 1
    outer = new.filter(ImageFilter.MaxFilter(k))
    inner = new.filter(ImageFilter.MinFilter(k))
    band = ImageChops.subtract(outer, inner)
    mask = band
    if old_mask is not None:
        old = old_mask.convert("L").point(lambda v: 255 if v >= 128 else 0)
        if old_grow_px > 0:
            old = old.filter(ImageFilter.MaxFilter(2 * old_grow_px + 1))
        leftover = ImageChops.subtract(old, inner)
        mask = ImageChops.lighter(band, leftover)
    if mask.size != new.size:
        mask = mask.resize(new.size)
    return mask if mask.getbbox() else Image.new("L", new.size, 0)


def blend_region(mask, plate_size: tuple[int, int], margin: float = BLEND_MARGIN) -> tuple[int, int, int, int] | None:
    """The crop (x, y, w, h) the blend inpaint works on: the mask's box plus context, clamped to the still."""
    bb = mask_bbox(mask)
    if bb is None:
        return None
    x, y, w, h = bb
    mx, my = int(w * margin) + 16, int(h * margin) + 16
    x0, y0 = max(0, x - mx), max(0, y - my)
    x1, y1 = min(plate_size[0], x + w + mx), min(plate_size[1], y + h + my)
    return x0, y0, x1 - x0, y1 - y0


def paste_region(base, edited_crop, region: tuple[int, int, int, int], mask_crop, feather: int = 2):
    """Put the blended crop back: only the (lightly feathered) mask pixels of the region change."""
    from PIL import Image, ImageFilter

    x, y, w, h = region
    resample = getattr(Image, "Resampling", Image).LANCZOS
    patch = edited_crop.convert("RGB").resize((w, h), resample)
    m = mask_crop.convert("L").resize((w, h), resample)
    if feather > 0:
        m = m.filter(ImageFilter.GaussianBlur(radius=feather))
    out = base.convert("RGB").copy()
    out.paste(patch, (x, y), m)
    return out


# --- SAM 3.1 in the audio venv -------------------------------------------------------------------------------------
def sam_python() -> Path | None:
    """The audio venv's python (where sam3 is installed); AUDIO_VENV overrides, as start.sh does."""
    cands = []
    if os.environ.get("AUDIO_VENV"):
        cands.append(Path(os.path.expanduser(os.environ["AUDIO_VENV"])) / "bin" / "python")
    cands += [_REPO / ".venvs" / "audio" / "bin" / "python", Path("~/.venvs/aimm-audio/bin/python").expanduser()]
    return next((c for c in cands if c.exists()), None)


def run_sam_mask(image_path: str, out_path: str, sam_dir: str, *, text: str | None = None,
                 box_xyxy: list[float] | None = None, runner=None, python: str | None = None) -> dict:
    """Run `backend.engines.sam_cutout` in the audio venv and return its JSON report (score, coverage).

    The caller frees the GPU first: FLUX and SAM 3.1 do not need to share the card."""
    py = python or (str(sam_python()) if sam_python() else None)
    if py is None:
        raise CompositeError("missing_model_piece", "The audio venv (SAM 3.1) is not installed.")
    args = [py, "-m", "backend.engines.sam_cutout", "--image", image_path, "--out", out_path, "--sam-dir", sam_dir]
    if text:
        args += ["--text", text]
    if box_xyxy:
        args += ["--box", ",".join(f"{v:.1f}" for v in box_xyxy)]
    env = dict(os.environ, PYTHONPATH=str(_REPO))
    run = runner or (lambda a, e: subprocess.run(a, env=e, cwd=str(_REPO), capture_output=True, text=True,
                                                  timeout=SAM_TIMEOUT_S))
    proc = run(args, env)
    lines = [ln for ln in (proc.stdout or "").splitlines() if ln.startswith("{")]
    report = json.loads(lines[-1]) if lines else {}
    if proc.returncode != 0 or not report.get("ok"):
        code = report.get("error_code") or "segmentation_failed"
        msg = report.get("message") or (proc.stderr or "SAM 3.1 failed.").strip()[-400:]
        raise CompositeError(code, msg)
    return report
