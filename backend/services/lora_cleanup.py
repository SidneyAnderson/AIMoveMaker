"""Removing a LoRA from the library and merging duplicate LoRA rows (owner request, December 8, 2026).

Registry rows only: no LoRA file on disk is ever deleted or moved here.

References to a LoRA row:
- character_loras.lora_id and model_imports.lora_id (foreign keys);
- lora ids inside JSON columns (a shot's or keyframe's lora_stack, asset lineage, job route traces, prompts).
  Every table with a JSON column is scanned for the id text, so a new JSON column is covered without a code change.

Delete (soft, is_active=false, the row disappears from the library) is refused while a character, a shot or keyframe,
a queued or running job, or anything else that drives rendering references the row. Records that only say how a past
render was made (asset lineage, finished jobs, the import that created the row) are reported but do not block.

Merge repoints every reference from the duplicate rows to the kept row, collapses character links that become
duplicates of each other, gives the kept row the newest description, and deactivates the duplicates. It is allowed
only when the rows are the same file (same resolved path) or the same content (same SHA-256).
"""
import hashlib
import os
from pathlib import Path

from fastapi import status
from sqlalchemy import JSON, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.models.lora_registry import LoRARegistry
from backend.models.user import User
from backend.services.registry_service import _check_can_manage, _visible

# JSON columns whose contents decide what a render does. A reference here blocks a delete.
_BLOCKING_JSON = {
    ("video_clips", "lora_stack"), ("video_clips", "params"), ("video_clips", "character_ids"),
    ("keyframes", "lora_stack"), ("keyframes", "params"), ("keyframes", "character_ids"),
    ("prompt_templates", "lora_stack"),
}
# JSON columns that only record history.
_HISTORY_JSON = {("assets", "lineage"), ("jobs", "route_trace"), ("prompt_history", "lora_stack")}
_REGISTRY_TABLES = {"lora_registry", "character_loras", "model_imports"}
_LIVE_JOB_STATUSES = ("queued", "running", "pending")


def resolved_path(storage_path: str | None) -> str:
    if not storage_path:
        return ""
    p = Path(storage_path)
    if not p.is_absolute():
        from backend.services.character_service import resolve_lora_path

        p = Path(resolve_lora_path(storage_path))
    return os.path.realpath(p)


_hash_cache: dict[tuple[str, int, int], str] = {}


def file_sha256(path: str) -> str | None:
    """SHA-256 of the file, cached by (path, size, mtime). None when the file is missing."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    if not os.path.isfile(path):
        return None
    key = (path, st.st_size, int(st.st_mtime))
    if key not in _hash_cache:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 22), b""):
                h.update(chunk)
        _hash_cache[key] = h.hexdigest()
    return _hash_cache[key]


def content_hash(row: LoRARegistry) -> str | None:
    return (row.sha256_hash or "").lower() or file_sha256(resolved_path(row.storage_path))


def same_file(a: LoRARegistry, b: LoRARegistry) -> tuple[bool, str]:
    """True when both rows are the same file on disk or the same content."""
    pa, pb = resolved_path(a.storage_path), resolved_path(b.storage_path)
    if pa and pa == pb and os.path.exists(pa):
        return True, "same file"
    ha, hb = content_hash(a), content_hash(b)
    if ha and hb and ha == hb:
        return True, "same SHA-256"
    return False, "different files and content (or a file is missing, so it cannot be compared)"


def _json_tables():
    from backend.database import Base

    for table in Base.metadata.sorted_tables:
        if table.name in _REGISTRY_TABLES:
            continue
        cols = [c for c in table.columns if isinstance(c.type, JSON)]
        if cols:
            yield table, cols


def _contains(value, needle: str) -> bool:
    if isinstance(value, str):
        return needle in value
    if isinstance(value, dict):
        return any(_contains(v, needle) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains(v, needle) for v in value)
    return False


def _replace(value, old: str, new: str) -> tuple[object, int]:
    if isinstance(value, str):
        return (new, 1) if value == old else (value, 0)
    if isinstance(value, dict):
        out, n = {}, 0
        for k, v in value.items():
            out[k], c = _replace(v, old, new)
            n += c
        return out, n
    if isinstance(value, list):
        out, n = [], 0
        for v in value:
            r, c = _replace(v, old, new)
            out.append(r)
            n += c
        return out, n
    return value, 0


async def lora_references(db: AsyncSession, lora_id: str) -> dict:
    """Everything that points at this LoRA row. `blocking` is what stops a delete."""
    from backend.models.character import Character, CharacterLoRA
    from backend.models.model_import import ModelImport

    characters = []
    for link, character in (await db.execute(
            select(CharacterLoRA, Character).join(Character, Character.id == CharacterLoRA.character_id)
            .where(CharacterLoRA.lora_id == lora_id))).all():
        characters.append({"link_id": link.id, "character_id": character.id, "character": character.name,
                           "project_id": character.project_id, "is_keeper": bool(link.is_keeper)})
    imports = [i for (i,) in (await db.execute(
        select(ModelImport.id).where(ModelImport.lora_id == lora_id))).all()]

    json_refs: dict[str, int] = {}
    live_jobs = 0
    for table, cols in _json_tables():
        rows = (await db.execute(select(table))).mappings().all()
        for row in rows:
            for col in cols:
                if _contains(row[col.name], lora_id):
                    key = f"{table.name}.{col.name}"
                    json_refs[key] = json_refs.get(key, 0) + 1
                    if table.name == "jobs" and row.get("status") in _LIVE_JOB_STATUSES:
                        live_jobs += 1
    blocking_json = {k: v for k, v in json_refs.items() if tuple(k.split(".")) in _BLOCKING_JSON}
    history_json = {k: v for k, v in json_refs.items() if tuple(k.split(".")) not in _BLOCKING_JSON}
    blocking = {
        "characters": len(characters),
        "shots_and_keyframes": sum(v for k, v in blocking_json.items() if not k.startswith("prompt_templates")),
        "prompt_templates": blocking_json.get("prompt_templates.lora_stack", 0),
        "queued_or_running_jobs": live_jobs,
    }
    return {
        "lora_id": lora_id,
        "characters": characters,
        "imports": len(imports),
        "json_references": json_refs,
        "history_references": history_json,
        "blocking": blocking,
        "can_delete": not any(blocking.values()),
    }


def _blocking_text(refs: dict) -> str:
    b = refs["blocking"]
    parts = []
    if b["characters"]:
        names = sorted({c["character"] for c in refs["characters"]})
        parts.append(f"{b['characters']} character link(s) ({', '.join(names)})")
    if b["shots_and_keyframes"]:
        parts.append(f"{b['shots_and_keyframes']} shot or keyframe reference(s)")
    if b["prompt_templates"]:
        parts.append(f"{b['prompt_templates']} prompt template(s)")
    if b["queued_or_running_jobs"]:
        parts.append(f"{b['queued_or_running_jobs']} queued or running job(s)")
    return ", ".join(parts)


async def delete_lora_checked(db: AsyncSession, lora_id: str, user: User) -> dict:
    """Soft-delete a LoRA row unless something that drives rendering references it. Never touches the file."""
    from backend.services.registry_service import get_lora

    lora = await get_lora(db, lora_id, user)
    _check_can_manage(user, lora, "delete")
    refs = await lora_references(db, lora.id)
    if not refs["can_delete"]:
        raise_api_error(status.HTTP_409_CONFLICT, "resource_in_use",
                        f"{lora.display_name} is still used by {_blocking_text(refs)}. Remove those references first, "
                        "or merge it into another LoRA.", detail={"references": refs})
    lora.is_active = False
    await db.flush()
    return {"lora_id": lora.id, "deleted": True, "references": refs}


# ---------------------------------------------------------------------------
# Duplicates and merge
# ---------------------------------------------------------------------------

async def _active_loras(db: AsyncSession, user: User | None) -> list[LoRARegistry]:
    return list((await db.execute(select(LoRARegistry).where(
        LoRARegistry.is_active == True, _visible(LoRARegistry, user)))).scalars().all())  # noqa: E712


def _on_a_drive(row: LoRARegistry) -> bool:
    return resolved_path(row.storage_path).startswith("/mnt/a/")


async def _reference_total(db: AsyncSession, lora_id: str) -> int:
    refs = await lora_references(db, lora_id)
    return len(refs["characters"]) + sum(refs["json_references"].values()) + refs["imports"]


async def find_duplicate_groups(db: AsyncSession, user: User | None) -> list[dict]:
    """Groups of active LoRA rows that are the same file or the same content, each with a suggested kept row."""
    rows = await _active_loras(db, user)
    parent = list(range(len(rows)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            if same_file(rows[i], rows[j])[0]:
                parent[find(i)] = find(j)
    groups: dict[int, list[LoRARegistry]] = {}
    for i, row in enumerate(rows):
        groups.setdefault(find(i), []).append(row)

    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        info = []
        for row in members:
            info.append({
                "id": row.id, "name": row.name, "display_name": row.display_name,
                "storage_path": row.storage_path, "on_a_drive": _on_a_drive(row),
                "added_at": row.added_at.isoformat() if row.added_at else None,
                "description": row.description, "references": await _reference_total(db, row.id),
            })
        # Keep: a file on A:, then the most references, then the newest row.
        ranked = sorted(info, key=lambda r: (r["on_a_drive"], r["references"], r["added_at"] or ""), reverse=True)
        out.append({"suggested_keep_id": ranked[0]["id"], "rows": sorted(info, key=lambda r: r["added_at"] or "")})
    return out


async def merge_loras(db: AsyncSession, user: User, keep_id: str, merge_ids: list[str]) -> dict:
    """Repoint every reference from the duplicates to the kept row, then deactivate the duplicates. No file is touched."""
    from backend.models.character import CharacterLoRA
    from backend.models.model_import import ModelImport
    from backend.services.registry_service import get_lora

    merge_ids = [m for m in dict.fromkeys(merge_ids) if m != keep_id]
    if not merge_ids:
        raise_api_error(422, "profile_limit_violation", "Pick at least one other LoRA to merge into the kept one.")
    keep = await get_lora(db, keep_id, user)
    _check_can_manage(user, keep, "change")
    dups = []
    for mid in merge_ids:
        dup = await get_lora(db, mid, user)
        _check_can_manage(user, dup, "delete")
        ok, why = same_file(keep, dup)
        if not ok:
            raise_api_error(status.HTTP_409_CONFLICT, "lora_not_duplicate",
                            f"{dup.display_name} is not a duplicate of {keep.display_name}: {why}. Nothing was merged.",
                            detail={"keep_id": keep.id, "merge_id": dup.id})
        dups.append(dup)

    report = {"keep_id": keep.id, "merged": [], "repointed": {}}

    def bump(key: str, n: int = 1):
        report["repointed"][key] = report["repointed"].get(key, 0) + n

    for dup in dups:
        # Foreign keys
        for link in (await db.execute(select(CharacterLoRA).where(CharacterLoRA.lora_id == dup.id))).scalars().all():
            link.lora_id = keep.id
            bump("character_loras")
        for imp in (await db.execute(select(ModelImport).where(ModelImport.lora_id == dup.id))).scalars().all():
            imp.lora_id = keep.id
            bump("model_imports")
        await db.flush()
        # JSON columns
        for table, cols in _json_tables():
            rows = (await db.execute(select(table))).mappings().all()
            for row in rows:
                changes = {}
                for col in cols:
                    new_value, n = _replace(row[col.name], dup.id, keep.id)
                    if n:
                        changes[col.name] = new_value
                        bump(f"{table.name}.{col.name}", n)
                if changes:
                    pk = list(table.primary_key.columns)[0]
                    await db.execute(table.update().where(pk == row[pk.name]).values(**changes))
        # Description: the newest non-empty one wins.
        candidates = [r for r in (keep, dup) if r.description]
        if candidates:
            newest = max(candidates, key=lambda r: r.added_at)
            keep.description = newest.description
        dup.is_active = False
        report["merged"].append({"id": dup.id, "name": dup.name})

    # Collapse character links that now point at the same LoRA twice for one character and base model.
    links = (await db.execute(select(CharacterLoRA).where(CharacterLoRA.lora_id == keep.id))).scalars().all()
    seen: dict[tuple[str, str], CharacterLoRA] = {}
    for link in sorted(links, key=lambda l: (not l.is_keeper,)):  # keepers first
        key = (link.character_id, link.base_model or "")
        if key in seen:
            await db.delete(link)
            bump("character_links_collapsed")
        else:
            seen[key] = link
    await db.flush()
    return report
