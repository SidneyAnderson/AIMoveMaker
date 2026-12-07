"""Keyframe still routing and FLUX character-still defaults (v1.6 C1, C4, C9).

Named characters with a FLUX.1 Dev keeper LoRA use flux1_dev. Every other text-to-image still (plates,
backgrounds, props, non-character shots) uses MiniMax-H3-Image when it is installed, acknowledged and fits, else
Z-Image Turbo (v1.6 C15, owner decision December 6, 2026). Krea 2 Turbo is an optional Admin-acknowledged pick, not a
default. Klein does edits. flux1_dev is never the global default.
"""
from __future__ import annotations

FLUX_KEY = "flux1_dev"
FLUX_BASE = "FLUX.1 Dev"
KREA_KEY = "krea_2_turbo"  # optional (C15-04)
H3_IMAGE_KEY = "minimax_h3_image"
ZIMAGE_KEY = "z_image_turbo"
KLEIN_KEY = "flux_3_image_klein"

# Producer's ComfyUI euler/simple is the flow-match Euler the Diffusers FLUX pipeline already uses.
# The app does not swap that scheduler. True CFG stays off (cfg 1.0); guidance 3.5 is the distilled embedding.
FLUX_STILL_DEFAULTS = {
    "steps": 28,
    "steps_min": 20,
    "steps_max": 50,
    "guidance": 3.5,
    "guidance_min": 1.5,
    "guidance_max": 5.0,
    "cfg": 1.0,
    "lora_strength": 1.0,
    "lora_clip_strength": 1.0,
    "scheduler": "euler/simple",
    "candidates": 4,
    "candidates_min": 4,
    "candidates_max": 8,
    "size": (1344, 768),
}


def candidate_count(requested: int | None) -> int:
    n = FLUX_STILL_DEFAULTS["candidates"] if requested is None else int(requested)
    lo, hi = FLUX_STILL_DEFAULTS["candidates_min"], FLUX_STILL_DEFAULTS["candidates_max"]
    return max(lo, min(hi, n))


def candidate_seeds(base_seed: int | None, count: int) -> list[int]:
    if base_seed is None or base_seed < 0:
        return []
    return [int(base_seed) + i for i in range(count)]


def keeper_flux_lora(character: dict) -> dict | None:
    for lora in character.get("loras") or []:
        if lora.get("is_keeper") and (lora.get("base_model") or FLUX_BASE) == FLUX_BASE:
            return lora
    return None


def h3_subject_map(characters: list[dict], approved_still_id: str | None = None) -> dict:
    """C2-04 / C7: characters in order. Subject i is the description; Picture i is the portrait.

    When an approved still is the scene plate it is Picture 1 and portraits follow (C7-03).
    The single-character FL2VA path records the same order without that shift.
    """
    subjects = []
    for i, character in enumerate(characters, start=1):
        subjects.append({
            "index": i,
            "name": character.get("name"),
            "subject": character.get("description") or "",
            "picture_asset_id": character.get("portrait_asset_id"),
        })
    return {"subjects": subjects, "approved_still_asset_id": approved_still_id}


def select_character_loras(characters: list[dict], *, allow_stack: bool) -> tuple[list[dict], list[str]]:
    """Default is one LoRA, the lead character's keeper. Two is an explicit override with a warning.

    Three or more is refused: the owner allowed two behind a warning, and no stacked-LoRA measurement exists.
    """
    keepers = []
    for character in characters:
        lora = keeper_flux_lora(character)
        if lora:
            keepers.append({**lora, "character": character.get("name")})
    if len(keepers) <= 1:
        return keepers, []
    if not allow_stack:
        return keepers[:1], []
    if len(keepers) > 2:
        raise StackLimit("lora_stack_unverified",
                         "At most two character LoRAs can be stacked, and only as an explicit override.")
    return keepers, ["lora_stack_unverified"]


class StackLimit(Exception):
    def __init__(self, error_code: str, message: str):
        super().__init__(message)
        self.error_code = error_code
        self.message = message


def preferred_model_key(*, is_edit: bool, characters: list[dict] | None) -> str:
    """Routing intent. The live default still has to pass its own gates (MiniMax-H3-Image, else Z-Image, C15)."""
    characters = characters or []
    if any(keeper_flux_lora(c) for c in characters):
        return FLUX_KEY
    if is_edit:
        return KLEIN_KEY
    return H3_IMAGE_KEY


def plan_flux_character_still(
    characters: list[dict],
    *,
    canvas_w: int,
    canvas_h: int,
    prompt: str = "",
    allow_stack: bool = False,
    candidates: int | None = None,
) -> dict:
    """Defaults for a FLUX character still (C9). Size follows the project when that size is whitelisted."""
    from backend.resolutions import map_still_to_canvas, resolve_requested_size

    loras, warnings = select_character_loras(characters, allow_stack=allow_stack)
    if not loras:
        raise StackLimit("image_default_unavailable", "No character has a FLUX.1 Dev keeper LoRA.")
    mapped = map_still_to_canvas(FLUX_KEY, canvas_w, canvas_h)
    if mapped is None:
        raise StackLimit("resolution_not_supported",
                         f"FLUX.1 Dev is not offered for a {canvas_w}x{canvas_h} project.")
    # Prefer the project canvas when FLUX was trained to match it (1344x768 on a 16:9 project).
    if (canvas_w, canvas_h) == tuple(FLUX_STILL_DEFAULTS["size"]) or mapped.get("resize") is None:
        size = resolve_requested_size(FLUX_KEY, canvas_w, canvas_h, canvas_w, canvas_h)
    else:
        size = {"width": canvas_w, "height": canvas_h, **mapped, "error": None}
    count = candidate_count(candidates)
    lead = loras[0]
    seeds = candidate_seeds(lead.get("seed"), count)
    trigger = lead.get("trigger") or ""
    full_prompt = f"{trigger}, {prompt}".strip(", ") if trigger else prompt
    strength = float(lead.get("strength") if lead.get("strength") is not None else FLUX_STILL_DEFAULTS["lora_strength"])
    stack = []
    for lora in loras:
        w = float(lora.get("strength") if lora.get("strength") is not None else 1.0)
        stack.append({
            "name": lora.get("name") or lora.get("file") or lora.get("character"),
            "storage_path": lora.get("storage_path") or "",
            "lora_id": lora.get("lora_id"),
            "weight": w,
            "clip_weight": w,
            "trigger": lora.get("trigger"),
        })
    others = [c for c in characters if c.get("name") != lead.get("character") and keeper_flux_lora(c)]
    trace = {
        "model": FLUX_KEY,
        "pipeline": "FluxPipeline",
        "width": size["generate_width"],
        "height": size["generate_height"],
        "steps": FLUX_STILL_DEFAULTS["steps"],
        "guidance": FLUX_STILL_DEFAULTS["guidance"],
        "cfg": FLUX_STILL_DEFAULTS["cfg"],
        "scheduler": FLUX_STILL_DEFAULTS["scheduler"],
        "negative_prompt": None,
        "lora": stack[0]["name"],
        "trigger": trigger,
        "lora_strength": strength,
        "lora_clip_strength": stack[0]["clip_weight"],
        "loras": [{"name": s["name"], "trigger": s["trigger"], "strength": s["weight"]} for s in stack],
        "seeds": seeds,
        "candidates": count,
        "resize": size.get("resize"),
        "warnings": warnings,
        "face_detail_for": [c.get("name") for c in others],
        **h3_subject_map(characters),
    }
    return {
        "machine_key": FLUX_KEY,
        "prompt": full_prompt,
        "width": size["generate_width"],
        "height": size["generate_height"],
        "steps": FLUX_STILL_DEFAULTS["steps"],
        "guidance": FLUX_STILL_DEFAULTS["guidance"],
        "cfg": FLUX_STILL_DEFAULTS["cfg"],
        "scheduler": FLUX_STILL_DEFAULTS["scheduler"],
        "lora_stack": stack,
        "seeds": seeds,
        "variation_count": count,
        "warnings": warnings,
        "route_trace": trace,
        "resize": size.get("resize"),
    }


def plan_plate_or_edit(*, is_edit: bool, canvas_w: int, canvas_h: int, machine_key: str | None = None) -> dict:
    """The caller's live model (else MiniMax-H3-Image, C15) for plates, Klein for edits, with the C6-05 mapping."""
    from backend.resolutions import map_still_to_canvas

    key = machine_key or (KLEIN_KEY if is_edit else H3_IMAGE_KEY)
    mapped = map_still_to_canvas(key, canvas_w, canvas_h)
    if mapped is None and not is_edit:
        key = ZIMAGE_KEY
        mapped = map_still_to_canvas(key, canvas_w, canvas_h)
    if mapped is None:
        raise StackLimit("resolution_not_supported", f"{key} is not offered for a {canvas_w}x{canvas_h} project.")
    return {
        "machine_key": key,
        "width": mapped["generate_width"],
        "height": mapped["generate_height"],
        "resize": mapped.get("resize"),
        "route_trace": {"model": key, "resize": mapped.get("resize"),
                        "width": mapped["generate_width"], "height": mapped["generate_height"]},
    }
