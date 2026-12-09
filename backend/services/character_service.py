"""Character registry (v1.6 Section C2). Example production seeds are fixtures, not rows this service inserts."""
from pathlib import Path

from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from backend.api_errors import raise_api_error
from backend.config import get_settings
from backend.descriptions import character_lora_description
from backend.face_detail import is_excluded_identity_lora
from backend.models.character import Character, CharacterLoRA
from backend.models.lora_registry import LoRARegistry
from backend.models.project_member import ProjectMember
from backend.models.user import User
from backend.still_routing import FLUX_BASE, plan_flux_character_still

FLUX_ARCHITECTURE = "flux1_dev"


def resolve_lora_path(storage_path: str) -> str:
    path = Path(storage_path)
    if path.is_absolute():
        return str(path)
    root = get_settings().FLUX_LORA_ROOT
    if root:
        return str(Path(root) / storage_path)
    return storage_path


async def _can_edit(db: AsyncSession, user: User, character: Character) -> bool:
    if user.global_role == "admin" or character.owner_id == user.id:
        return True
    if not character.project_id:
        return False
    roles = set((await db.execute(select(ProjectMember.role).where(
        ProjectMember.project_id == character.project_id, ProjectMember.user_id == user.id))).scalars().all())
    return bool(roles & {"creative", "engineer", "admin"})


async def _require_edit(db: AsyncSession, user: User, character: Character) -> None:
    if not await _can_edit(db, user, character):
        raise_api_error(status.HTTP_403_FORBIDDEN, "insufficient_role",
                        "You cannot change this character.")


def _lora_payload(link: CharacterLoRA, row: LoRARegistry | None) -> dict:
    return {
        "id": link.id, "character_id": link.character_id, "lora_id": link.lora_id,
        "trigger": link.trigger, "strength": link.strength, "seed": link.seed,
        "is_keeper": link.is_keeper, "base_model": link.base_model, "known_issues": link.known_issues,
        "storage_path": row.storage_path if row else None,
        "name": row.display_name if row else None,
    }


async def character_payload(db: AsyncSession, character: Character) -> dict:
    links = (await db.execute(select(CharacterLoRA).where(CharacterLoRA.character_id == character.id))).scalars().all()
    loras = []
    for link in links:
        row = await db.get(LoRARegistry, link.lora_id)
        loras.append(_lora_payload(link, row))
    return {
        "id": character.id, "project_id": character.project_id, "owner_id": character.owner_id,
        "name": character.name, "description": character.description,
        "portrait_asset_id": character.portrait_asset_id, "identity_notes": character.identity_notes,
        "loras": loras, "created_at": character.created_at, "updated_at": character.updated_at,
    }


async def list_characters(db: AsyncSession, user: User, project_id: str | None) -> list[dict]:
    q = select(Character).options(selectinload(Character.loras))
    if project_id:
        q = q.where(Character.project_id == project_id)
    elif user.global_role != "admin":
        q = q.where(Character.owner_id == user.id, Character.project_id.is_(None))
    else:
        q = q.where(Character.project_id.is_(None))
    rows = (await db.execute(q.order_by(Character.name))).scalars().all()
    return [await character_payload(db, row) for row in rows]


async def create_character(db: AsyncSession, user: User, data: dict) -> dict:
    if data.get("project_id"):
        roles = set((await db.execute(select(ProjectMember.role).where(
            ProjectMember.project_id == data["project_id"], ProjectMember.user_id == user.id))).scalars().all())
        if user.global_role != "admin" and not (roles & {"creative", "engineer", "admin"}):
            raise_api_error(status.HTTP_403_FORBIDDEN, "insufficient_role",
                            "Creative, Engineer or Admin can add a project character.")
    character = Character(
        project_id=data.get("project_id"), owner_id=user.id, name=data["name"],
        description=data.get("description") or "", portrait_asset_id=data.get("portrait_asset_id"),
        identity_notes=data.get("identity_notes"))
    db.add(character)
    await db.flush()
    return await character_payload(db, character)


async def get_character(db: AsyncSession, character_id: str) -> Character:
    row = await db.get(Character, character_id)
    if row is None:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Character not found")
    return row


async def update_character(db: AsyncSession, user: User, character_id: str, data: dict) -> dict:
    character = await get_character(db, character_id)
    await _require_edit(db, user, character)
    for key, value in data.items():
        if value is not None and hasattr(character, key):
            setattr(character, key, value)
    await db.flush()
    return await character_payload(db, character)


async def delete_character(db: AsyncSession, user: User, character_id: str) -> None:
    character = await get_character(db, character_id)
    await _require_edit(db, user, character)
    await db.delete(character)
    await db.flush()


async def _clear_other_keepers(db: AsyncSession, character_id: str, base_model: str, keep_id: str | None) -> None:
    rows = (await db.execute(select(CharacterLoRA).where(
        CharacterLoRA.character_id == character_id, CharacterLoRA.base_model == base_model,
        CharacterLoRA.is_keeper.is_(True)))).scalars().all()
    for row in rows:
        if row.id != keep_id:
            row.is_keeper = False


async def add_lora(db: AsyncSession, user: User, character_id: str, data: dict) -> dict:
    character = await get_character(db, character_id)
    await _require_edit(db, user, character)
    names = (data.get("name"), data.get("storage_path"), data.get("trigger"))
    if is_excluded_identity_lora(*names):
        raise_api_error(422, "profile_limit_violation",
                        "The Krea 2 identity-edit V2 LoRA is excluded (v1.6 C13-04).")
    base_model = data.get("base_model") or FLUX_BASE
    lora_id = data.get("lora_id")
    if not lora_id:
        path = resolve_lora_path(data.get("storage_path") or "")
        if not path:
            raise_api_error(422, "profile_limit_violation", "A LoRA id or a storage path is required.")
        row = LoRARegistry(
            name=data.get("name") or Path(path).stem, display_name=data.get("name") or Path(path).stem,
            architecture=FLUX_ARCHITECTURE if base_model == FLUX_BASE else base_model,
            storage_path=path, trigger_words=[data["trigger"]], added_by=user.id, owner_id=user.id,
            base_model=base_model, visibility="global" if user.global_role == "admin" else "user",
            weight_default=float(data.get("strength") or 1.0),
            description=character_lora_description(character.name, base_model))
        db.add(row)
        await db.flush()
        lora_id = row.id
    else:
        row = await db.get(LoRARegistry, lora_id)
        if row is None:
            raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "LoRA not found")
        if is_excluded_identity_lora(row.name, row.storage_path, row.display_name):
            raise_api_error(422, "profile_limit_violation",
                            "The Krea 2 identity-edit V2 LoRA is excluded (v1.6 C13-04).")
        base_model = data.get("base_model") or row.base_model or base_model
    link = CharacterLoRA(
        character_id=character.id, lora_id=lora_id, trigger=data["trigger"],
        strength=float(data.get("strength") if data.get("strength") is not None else 1.0),
        seed=data.get("seed"), is_keeper=bool(data.get("is_keeper")), base_model=base_model,
        known_issues=data.get("known_issues"))
    db.add(link)
    await db.flush()
    if link.is_keeper:
        await _clear_other_keepers(db, character.id, base_model, link.id)
    await db.flush()
    stored = await db.get(LoRARegistry, lora_id)
    return _lora_payload(link, stored)


async def update_lora_link(db: AsyncSession, user: User, character_id: str, link_id: str, data: dict) -> dict:
    character = await get_character(db, character_id)
    await _require_edit(db, user, character)
    link = await db.get(CharacterLoRA, link_id)
    if link is None or link.character_id != character.id:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Character LoRA not found")
    for key in ("trigger", "strength", "seed", "known_issues"):
        if data.get(key) is not None:
            setattr(link, key, data[key])
    if data.get("is_keeper") is not None:
        if data["is_keeper"]:
            # Demote the old keeper first: setting this link first and then querying autoflushes two keepers and
            # breaks the one-keeper index (500 in the December 7, 2026 MesaAI run).
            await _clear_other_keepers(db, character.id, link.base_model, link.id)
            await db.flush()
        link.is_keeper = bool(data["is_keeper"])
    await db.flush()
    return _lora_payload(link, await db.get(LoRARegistry, link.lora_id))


async def remove_lora_link(db: AsyncSession, user: User, character_id: str, link_id: str) -> None:
    """Unlink a LoRA from a character. The registry row and the file on disk are kept; past renders keep their ids."""
    character = await get_character(db, character_id)
    await _require_edit(db, user, character)
    link = await db.get(CharacterLoRA, link_id)
    if link is None or link.character_id != character.id:
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Character LoRA not found")
    await db.delete(link)
    await db.flush()


async def characters_for_ids(db: AsyncSession, ids: list[str] | None) -> list[dict]:
    """Ordered character dicts for still and shot routing."""
    out = []
    for character_id in ids or []:
        character = await db.get(Character, character_id)
        if character is None:
            continue
        payload = await character_payload(db, character)
        payload["loras"] = [{**lora, "file": lora.get("name")} for lora in payload["loras"]]
        out.append(payload)
    return out


def test_render_plan(character: dict, *, canvas_w: int = 1344, canvas_h: int = 768) -> dict:
    """One still request with the stored trigger, strength and seed (C2-07). Four candidates by default."""
    return plan_flux_character_still(
        [character], canvas_w=canvas_w, canvas_h=canvas_h, prompt=character.get("description") or "")
