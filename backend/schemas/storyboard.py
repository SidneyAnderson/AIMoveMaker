"""Storyboard and keyframe schemas."""
from datetime import datetime

from pydantic import BaseModel, field_validator, model_validator


class StoryboardResponse(BaseModel):
    id: str
    project_id: str
    created_by: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}


class StoryboardReorderRequest(BaseModel):
    keyframe_ids: list[str]  # ordered list of keyframe IDs


# --- Keyframes ---

class KeyframeCreate(BaseModel):
    positive_prompt: str | None = None
    prompt: str | None = None  # alias for positive_prompt (frontend convenience)
    negative_prompt: str | None = None
    neg_prompt_scope: str = "global"
    mode: str = "t2i"
    seed: int = -1
    seed_mode: str = "random"
    variation_count: int = 1
    model_id: str | None = None
    lora_stack: list | None = None
    params: dict | None = None
    cn_enabled: bool = False
    cn_type: str | None = None
    cn_control_asset_id: str | None = None
    cn_strength: float | None = None
    cn_start_pct: float | None = None
    cn_end_pct: float | None = None
    insert_after: str | None = None  # keyframe ID to insert after
    order_index: int | None = None  # alias for insert position

    @model_validator(mode="before")
    @classmethod
    def map_prompt_alias(cls, data):
        """Allow 'prompt' as alias for 'positive_prompt'."""
        if isinstance(data, dict):
            if data.get("prompt") and not data.get("positive_prompt"):
                data["positive_prompt"] = data["prompt"]
        return data
    structured_prompt_json: dict | None = None
    structured_prompt_draft_json: dict | None = None
    refmods_json: list | None = None
    character_ids: list[str] | None = None
    width: int | None = None
    height: int | None = None
    allow_lora_stack: bool = False


class ItemEditRequest(BaseModel):
    """Klein item edit (v1.6 C5-05). protect_faces defaults on."""
    prompt: str
    protect_faces: bool = True
    face_boxes: list[dict] | None = None
    source_asset_id: str | None = None


class FacePassRequest(BaseModel):
    """Face detail pass (v1.6 C5). Route B (default, `flux_inpaint`): FLUX.1 Dev inpaint of one face with the
    character's keeper LoRA. Route H (`h3_image`, trial): MiniMax-H3-Image edit of the face crop with the
    character's portrait."""
    character_id: str
    route: str | None = None
    face_box: list[float]
    source_asset_id: str | None = None
    strength: float | None = None
    seed: int | None = None
    prompt: str | None = None


class CharacterCompositeRequest(BaseModel):
    """Character composite: the character rendered alone with their keeper FLUX LoRA, cut out with SAM 3.1 and
    placed into person_box ([x, y, w, h], top of the head down) of the still. `prompt` describes the pose, framing,
    wardrobe and light of the solo render; the trigger is added. remove_existing segments the person already in the
    box and paints them out first (a clean plate, no LoRA). flip mirrors the solo render, for when FLUX turns the
    person the wrong way. background describes what the clean plate should show behind the old person.
    remove_boxes ([[x, y, w, h], ...], up to 4) cover parts of the old person outside person_box, such as a hand on
    someone's chest; they are painted out with the old person and do not move the new one."""
    character_id: str
    person_box: list[float]
    prompt: str
    source_asset_id: str | None = None
    remove_existing: bool = True
    remove_boxes: list[list[float]] | None = None
    flip: bool = False
    background: str | None = None
    blend_strength: float | None = None
    colour_match: float | None = None
    seed: int | None = None


class KeyframeUpdate(BaseModel):
    positive_prompt: str | None = None
    negative_prompt: str | None = None
    neg_prompt_scope: str | None = None
    mode: str | None = None
    seed: int | None = None
    seed_mode: str | None = None
    variation_count: int | None = None
    model_id: str | None = None
    lora_stack: list | None = None
    params: dict | None = None
    cn_enabled: bool | None = None
    cn_type: str | None = None
    cn_control_asset_id: str | None = None
    cn_strength: float | None = None
    cn_start_pct: float | None = None
    cn_end_pct: float | None = None
    selected_asset_id: str | None = None
    structured_prompt_json: dict | None = None
    structured_prompt_draft_json: dict | None = None
    refmods_json: list | None = None
    # Audit P0 item 1: the character picker. A character with a keeper FLUX LoRA routes the still to FLUX.1 Dev;
    # none routes it back to the C15 plain-T2I default.
    character_ids: list[str] | None = None


class KeyframeResponse(BaseModel):
    id: str
    storyboard_id: str
    index: int
    positive_prompt: str | None = None
    prompt: str | None = None  # alias for positive_prompt (frontend convenience)
    negative_prompt: str | None = None
    neg_prompt_scope: str
    mode: str
    seed: int
    seed_mode: str
    variation_count: int
    model_id: str | None = None
    lora_stack: list | None = None
    params: dict | None = None
    cn_enabled: bool
    cn_type: str | None = None
    cn_control_asset_id: str | None = None
    cn_strength: float | None = None
    cn_start_pct: float | None = None
    cn_end_pct: float | None = None
    selected_asset_id: str | None = None
    candidate_asset_ids: list | None = None
    created_by: str
    created_at: datetime
    updated_at: datetime

    model_config = {"from_attributes": True}

    structured_prompt_json: dict | None = None
    structured_prompt_draft_json: dict | None = None
    refmods_json: list | None = None
    character_ids: list | None = None
    route_trace: dict | None = None

    @model_validator(mode="after")
    def populate_prompt_alias(self):
        """Mirror positive_prompt to prompt for frontend convenience."""
        if self.positive_prompt and not self.prompt:
            self.prompt = self.positive_prompt
        return self


class KeyframeListResponse(BaseModel):
    items: list[KeyframeResponse]
    total: int
    page: int = 1
    page_size: int = 100
    pages: int = 1
