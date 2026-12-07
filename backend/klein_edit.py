"""Klein item edit (v1.6 C5-05 / C14).

FLUX 3 Image Klein adds and removes props, wardrobe, and background on a still that FLUX.1 Dev
and a character LoRA already made. Klein does not load those LoRAs. The face detail pass is a
separate operation and is not started here. Neither one starts the other.
"""
from __future__ import annotations

FACE_SIMILARITY_MIN = 0.85
FACE_PROTECT_MARGIN = 0.15


def cover_crop_edges(src_w: int, src_h: int, canvas_w: int, canvas_h: int) -> dict:
    """Pixels removed by the C6 center cover-crop, before any downscale."""
    target = canvas_w / canvas_h
    src = src_w / src_h
    left = right = top = bottom = 0
    if src > target + 1e-6:
        new_w = int(round(src_h * target))
        left = max(0, (src_w - new_w) // 2)
        right = src_w - new_w - left
    elif src < target - 1e-6:
        new_h = int(round(src_w / target))
        top = max(0, (src_h - new_h) // 2)
        bottom = src_h - new_h - top
    return {"crop_left": left, "crop_right": right, "crop_top": top, "crop_bottom": bottom}


def plan_klein_item_edit(
    *,
    prompt: str,
    canvas_w: int,
    canvas_h: int,
    source_asset_id: str,
    character_names: list[str] | None = None,
    protect_faces: bool = True,
    face_boxes: list[dict] | None = None,
) -> dict:
    """Plan one item edit. Character LoRAs are not attached. The face detail pass is not queued."""
    from backend.resolutions import map_still_to_canvas
    from backend.still_routing import KLEIN_KEY, StackLimit

    names = list(character_names or [])
    mapped = map_still_to_canvas(KLEIN_KEY, canvas_w, canvas_h)
    if mapped is None:
        raise StackLimit("resolution_not_supported",
                         f"FLUX 3 Image Klein is not offered for a {canvas_w}x{canvas_h} project.")
    resize = dict(mapped["resize"]) if mapped.get("resize") else None
    if resize:
        resize.update(cover_crop_edges(resize["source_width"], resize["source_height"], canvas_w, canvas_h))
    boxes = [_box(b) for b in (face_boxes or [])]
    checks = ["head_size", "face_similarity"] if (names or boxes) else []
    trace = {
        "operation": "item_edit",
        "model": KLEIN_KEY,
        "pipeline": "inpaint",
        "prompt": prompt,
        "width": mapped["generate_width"],
        "height": mapped["generate_height"],
        "resize": resize,
        "lora_stack": [],
        "character_loras": "not_loaded",
        "face_detail_pass": False,
        "protect_faces": bool(protect_faces),
        "face_boxes": boxes if protect_faces else [],
        "characters": names,
        "source_asset_id": source_asset_id,
        "likeness_checks": checks,
        "similarity_min": FACE_SIMILARITY_MIN,
        "head_size_limit": 0.05,
        "auto_accept": None,
        "show_both_versions": False,
        "versions": {"before": source_asset_id, "after": None},
    }
    return {"route_trace": trace, "width": mapped["generate_width"], "height": mapped["generate_height"]}


def _box(raw: dict) -> dict:
    return {"x": int(raw["x"]), "y": int(raw["y"]), "width": int(raw["width"]), "height": int(raw["height"])}


def protect_faces_mask(size: tuple[int, int], face_boxes: list[dict], *, margin: float = FACE_PROTECT_MARGIN):
    """Editable mask. 255 is editable. Face boxes, grown by `margin`, are 0."""
    from PIL import Image

    width, height = size
    mask = Image.new("L", (width, height), 255)
    for box in face_boxes:
        x, y, w, h = box["x"], box["y"], box["width"], box["height"]
        mx, my = int(round(w * margin)), int(round(h * margin))
        x0 = max(0, x - mx)
        y0 = max(0, y - my)
        x1 = min(width, x + w + mx)
        y1 = min(height, y + h + my)
        if x1 > x0 and y1 > y0:
            mask.paste(0, (x0, y0, x1, y1))
    return mask


def face_similarity(before, after) -> float:
    """1 is the same face crop. Mean absolute difference of 64x64 grayscale crops, subtracted from 1."""
    from PIL import Image

    resample = getattr(Image, "Resampling", Image).BILINEAR
    a = before.convert("L").resize((64, 64), resample)
    b = after.convert("L").resize((64, 64), resample)
    diff = sum(abs(p - q) for p, q in zip(a.getdata(), b.getdata())) / (64 * 64)
    return 1.0 - (diff / 255.0)


def pad_to_generate_size(image, resize: dict | None):
    """Place a canvas still onto Klein's generate size. The pad is the inverse of the C6 center crop."""
    from PIL import Image

    if not resize:
        return image
    left, right = int(resize.get("crop_left") or 0), int(resize.get("crop_right") or 0)
    top, bottom = int(resize.get("crop_top") or 0), int(resize.get("crop_bottom") or 0)
    generate = (int(resize["source_width"]), int(resize["source_height"]))
    if image.size == generate or (left == right == top == bottom == 0):
        return image
    out = Image.new(image.mode, generate)
    out.paste(image, (left, top))
    if left:
        out.paste(image.crop((0, 0, 1, image.height)).resize((left, image.height)), (0, top))
    if right:
        out.paste(image.crop((image.width - 1, 0, image.width, image.height)).resize((right, image.height)),
                  (generate[0] - right, top))
    if top:
        out.paste(out.crop((0, top, generate[0], top + 1)).resize((generate[0], top)), (0, 0))
    if bottom:
        out.paste(out.crop((0, top + image.height - 1, generate[0], top + image.height)).resize((generate[0], bottom)),
                  (0, generate[1] - bottom))
    return out


def shift_boxes(face_boxes: list[dict], dx: int, dy: int) -> list[dict]:
    return [{**box, "x": int(box["x"]) + dx, "y": int(box["y"]) + dy,
             "width": int(box["width"]), "height": int(box["height"])} for box in face_boxes]


def _warn_no_detector(reason: str) -> None:
    from loguru import logger

    logger.warning(f"Face detection unavailable ({reason}); protect-faces and likeness checks see no faces")


def detect_face_boxes(image) -> list[dict]:
    """Frontal-face boxes when OpenCV is installed. An empty list means nothing was detected."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        _warn_no_detector("OpenCV is not installed")
        return []
    if not hasattr(cv2, "CascadeClassifier"):  # OpenCV 5 moved Haar cascades out of the main package
        _warn_no_detector(f"OpenCV {getattr(cv2, '__version__', '?')} has no CascadeClassifier; install 4.x")
        return []
    gray = cv2.cvtColor(np.array(image.convert("RGB")), cv2.COLOR_RGB2GRAY)
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    found = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5)
    return [{"x": int(x), "y": int(y), "width": int(w), "height": int(h)} for (x, y, w, h) in found]


def stage_item_edit_inputs(source_image, resize: dict | None, face_boxes: list[dict] | None,
                           protect: bool, work_dir: str) -> dict:
    """Write the Klein-sized still and the protect-faces mask. 255 is editable."""
    import os

    staged = pad_to_generate_size(source_image, resize)
    dx = int((resize or {}).get("crop_left") or 0)
    dy = int((resize or {}).get("crop_top") or 0)
    boxes = shift_boxes(face_boxes or [], dx, dy) if protect else []
    if protect and not boxes:
        boxes = detect_face_boxes(staged)
    os.makedirs(work_dir, exist_ok=True)
    source_path = os.path.join(work_dir, "source.png")
    mask_path = os.path.join(work_dir, "mask.png")
    staged.save(source_path)
    protect_faces_mask(staged.size, boxes if protect else []).save(mask_path)
    return {"source_image_path": source_path, "mask_image_path": mask_path, "face_boxes": boxes}


def fit_edited_still(output_path: str, canvas_w: int, canvas_h: int):
    """Crop and downscale a Klein result onto the project canvas. Never upscales."""
    from PIL import Image

    from backend.resolutions import apply_center_downscale

    image = Image.open(output_path).convert("RGB")
    fitted = apply_center_downscale(image, canvas_w, canvas_h)
    fitted.save(output_path)
    return fitted


def _crop(image, box: dict):
    x, y, w, h = int(box["x"]), int(box["y"]), int(box["width"]), int(box["height"])
    x1, y1 = min(image.width, x + w), min(image.height, y + h)
    return image.crop((max(0, x), max(0, y), max(x + 1, x1), max(y + 1, y1)))


def assess_likeness(before, after, face_boxes: list[dict] | None, before_asset_id: str, after_asset_id: str) -> dict:
    """Head size and face similarity against the pre-edit faces. No detected face blocks auto-accept."""
    boxes = list(face_boxes or []) or detect_face_boxes(before)
    versions = {"before": before_asset_id, "after": after_asset_id}
    if not boxes:
        return {"auto_accept": False, "reasons": ["faces_not_detected"], "show_both_versions": True,
                "versions": versions}
    after_boxes = detect_face_boxes(after)
    head_before = max(int(box["height"]) for box in boxes)
    head_after = max(int(box["height"]) for box in after_boxes) if after_boxes else head_before
    similarity = min(face_similarity(_crop(before, box), _crop(after, box)) for box in boxes)
    out = review_item_edit(head_before=head_before, head_after=head_after, similarity=similarity,
                           before_asset_id=before_asset_id, after_asset_id=after_asset_id)
    out["measured"] = {"faces": len(boxes), "faces_after": len(after_boxes), "head_before_px": head_before,
                       "head_after_px": head_after, "head_change": round(abs(head_after - head_before) /
                                                                         max(1, head_before), 4),
                       "face_similarity_min": round(float(similarity), 4)}
    return out


def review_item_edit(*, head_before: float, head_after: float, similarity: float,
                     before_asset_id: str, after_asset_id: str) -> dict:
    """C5-01 head size plus face similarity. A failed check keeps both versions and blocks auto-accept."""
    from backend.face_detail import face_pass_auto_accept

    reasons = []
    if not face_pass_auto_accept(head_before, head_after):
        reasons.append("head_size")
    if similarity < FACE_SIMILARITY_MIN:
        reasons.append("face_similarity")
    blocked = bool(reasons)
    return {
        "auto_accept": not blocked,
        "reasons": reasons,
        "show_both_versions": blocked,
        "versions": {"before": before_asset_id, "after": after_asset_id},
    }
