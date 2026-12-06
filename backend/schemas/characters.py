"""Character registry schemas (v1.6 C2)."""
from datetime import datetime

from pydantic import BaseModel, Field


class CharacterLoRACreate(BaseModel):
    lora_id: str | None = None
    name: str | None = None
    storage_path: str | None = None
    trigger: str
    strength: float = 1.0
    seed: int | None = None
    is_keeper: bool = False
    base_model: str = "FLUX.1 Dev"
    known_issues: str | None = None


class CharacterLoRAUpdate(BaseModel):
    trigger: str | None = None
    strength: float | None = None
    seed: int | None = None
    is_keeper: bool | None = None
    known_issues: str | None = None


class CharacterLoRAResponse(BaseModel):
    id: str
    character_id: str
    lora_id: str
    trigger: str
    strength: float
    seed: int | None = None
    is_keeper: bool
    base_model: str
    known_issues: str | None = None
    storage_path: str | None = None
    name: str | None = None

    model_config = {"from_attributes": True}


class CharacterCreate(BaseModel):
    name: str
    description: str = ""
    project_id: str | None = None
    portrait_asset_id: str | None = None
    identity_notes: str | None = None


class CharacterUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    portrait_asset_id: str | None = None
    identity_notes: str | None = None


class CharacterResponse(BaseModel):
    id: str
    project_id: str | None = None
    owner_id: str
    name: str
    description: str
    portrait_asset_id: str | None = None
    identity_notes: str | None = None
    loras: list[CharacterLoRAResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class CharacterListResponse(BaseModel):
    items: list[CharacterResponse]
    total: int
