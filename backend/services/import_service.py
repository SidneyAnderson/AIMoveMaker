"""Import Model API side (PRD addendum v1.4 A6.2, A6.4, A6.6; v1.5 B5).

- start_import: Admin or Engineer only (IMPORT-01); local paths must sit inside the library roots (INSTALL-06);
  NVFP4 is the only quantization offered for H3 (measured), Diffusers the only runtime (B5-01).
- get_import: status for the importer or an Admin; others get 404. Only the original's basename is returned.
- dispose: delete / keep_move / keep_in_place, only after a passing gate (IMPORT-12), only by the owner or an Admin,
  and refused while an active project or job references the original (IMPORT-13). Nothing is deleted any other way
  (IMPORT-14, IMPORT-17).
"""
import os
import shutil
from pathlib import Path

from fastapi import status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.core_video import VISIBILITY
from backend.importer import staging_dir
from backend.library_paths import is_allowed, validate_library_path
from backend.models.job import Job
from backend.models.lora_registry import LoRARegistry
from backend.models.model_import import ModelImport
from backend.models.model_registry import ModelRegistry
from backend.models.user import User
from backend.services.library_service import require_library_operator

TARGET_QUANTS = ("nvfp4", "none")  # fp8 not offered for H3: not measured to fit (IMPORT-07)


async def start_import(db: AsyncSession, user: User, data: dict) -> ModelImport:
    await require_library_operator(db, user)  # IMPORT-01: 403 insufficient_role for Creative / Viewer
    source = data.get("source")
    if source not in ("civitai", "local", "huggingface"):
        raise_api_error(422, "profile_limit_violation", "source must be 'civitai', 'huggingface' or 'local'.")
    quant = data.get("target_quant") or "nvfp4"
    if quant not in TARGET_QUANTS:
        raise_api_error(422, "quantization_failed", f"target_quant must be one of {list(TARGET_QUANTS)} on this host.")
    if (data.get("target_runtime") or "diffusers") != "diffusers":
        raise_api_error(422, "profile_limit_violation", "Only the Diffusers runtime is measured for H3 (v1.5 B5-01).")
    if data.get("visibility") not in (None, *VISIBILITY):
        raise_api_error(422, "profile_limit_violation", f"visibility must be one of {list(VISIBILITY)}.")
    if data.get("core_video_model") not in (None, "minimax_h3"):
        raise_api_error(422, "core_model_required", "minimax_h3 is the only core video model (v1.5).")

    local_path = None
    if source == "local":
        local_path = validate_library_path(data.get("local_path") or "")
        if not os.path.exists(local_path):
            raise_api_error(422, "path_traversal", "The file does not exist.")
        size = os.path.getsize(local_path) if os.path.isfile(local_path) else sum(
            f.stat().st_size for f in Path(local_path).rglob("*") if f.is_file())
        staging_dir().mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(staging_dir()).free < size:  # A14.2: fail early on disk space
            raise_api_error(status.HTTP_409_CONFLICT, "insufficient_storage",
                            "Not enough free space for the converted copy.")
    elif source == "huggingface":
        # Syntax only here; the worker reads the repository's file list and fails the job with hf_* codes.
        from backend.integrations import huggingface as hf

        try:
            hf.parse_reference(data.get("hf_url"), data.get("hf_filename"), data.get("hf_revision"))
        except hf.HuggingFaceError as exc:
            raise_api_error(422, exc.error_code, exc.message)
    elif not (data.get("civitai_url") or data.get("civitai_id") or data.get("civitai_version_id")):
        raise_api_error(422, "civitai_not_found", "A Civitai URL, model id or version id is required.")

    options = {k: data.get(k) for k in ("name", "display_name", "visibility", "core_video_model",
                                        "lora_compatibility_notes", "h3_partition", "description",
                                        "hf_filename", "hf_revision") if data.get(k) is not None}
    options.setdefault("visibility", "global" if user.global_role == "admin" else "user")  # VIS-04
    job = Job(project_id=None, user_id=user.id, type="model_import", source_entity_type="library",
              source_entity_id="import", celery_queue="import_cpu", priority="normal")
    db.add(job)
    await db.flush()
    source_url = data.get("hf_url").strip() if source == "huggingface" else data.get("civitai_url")
    imp = ModelImport(job_id=job.id, imported_by=user.id, source=source, source_url=source_url,
                      civitai_id=data.get("civitai_id"), civitai_version_id=data.get("civitai_version_id"),
                      local_path=local_path, target_quant=quant, target_runtime="diffusers", status="staged",
                      options=options, source_metadata={})
    db.add(imp)
    await db.flush()
    job.source_entity_id = imp.id

    from backend import task_dispatch

    task_dispatch.dispatch("import.run_import", [imp.id], queue="import_cpu")  # 503 when Redis is down
    return imp


async def get_import(db: AsyncSession, user: User, import_id: str) -> ModelImport:
    imp = await db.get(ModelImport, import_id)
    if imp is None or (user.global_role != "admin" and imp.imported_by != user.id):
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Import not found")
    return imp


def lora_rating_view(lora) -> dict:
    return {"id": lora.id, "display_name": lora.display_name, "content_rating": lora.content_rating,
            "nsfw_flag": lora.nsfw_flag, "rating_source": lora.rating_source, "has_preview": lora.has_preview,
            "preview_source": lora.preview_source}


def import_view(imp: ModelImport, lora=None) -> dict:
    meta = imp.source_metadata or {}
    header = meta.get("header") or {}
    return {
        "id": imp.id, "job_id": imp.job_id, "status": imp.status, "source": imp.source,
        "detected_layout": imp.detected_layout, "target_quant": imp.target_quant, "gate_passed": imp.gate_passed,
        "gate": meta.get("gate"), "gate_log": imp.gate_log, "error_code": imp.error_code,
        "model_id": imp.model_id, "lora_id": imp.lora_id,
        "original_name": Path(imp.local_path).name if imp.local_path else meta.get("file_name"),
        "header": {k: header.get(k) for k in ("layout", "role", "quant_format", "tensor_count", "notes", "lora")},
        "civitai": {k: (meta.get("civitai") or {}).get(k) for k in ("model_name", "version_name", "base_model",
                                                                    "file_name")} if meta.get("civitai") else None,
        "huggingface": {k: (meta.get("huggingface") or {}).get(k) for k in ("repo_id", "path", "revision", "sha",
                                                                            "total_bytes", "gated", "base_model")}
        if meta.get("huggingface") else None,
        "disposition_available": imp.status == "awaiting_disposition" and imp.gate_passed,
        # The imported LoRA's content rating, for the "Needs rating" prompt at the end of the import flow.
        "lora": lora_rating_view(lora) if lora is not None else None,
        "created_at": imp.created_at, "updated_at": imp.updated_at,
    }


async def _original_in_use(db: AsyncSession, path: str) -> bool:
    """IMPORT-13: a registry row still pointing at the original, referenced by an active project or job."""
    from backend.services.registry_service import _active_references

    rows = (await db.execute(select(ModelRegistry.id).where(ModelRegistry.storage_path == path,
                                                            ModelRegistry.is_active == True))).scalars().all()  # noqa: E712
    for rid in rows:
        if await _active_references(db, model_id=rid):
            return True
    lrows = (await db.execute(select(LoRARegistry.id).where(LoRARegistry.storage_path == path,
                                                            LoRARegistry.is_active == True))).scalars().all()  # noqa: E712
    for lid in lrows:
        if await _active_references(db, lora_id=lid):
            return True
    busy = (await db.execute(select(Job.id).where(Job.status.in_(("queued", "running")),
                                                  Job.type == "model_import",
                                                  Job.source_entity_id != None))).scalars().all()  # noqa: E711
    others = (await db.execute(select(ModelImport.id).where(ModelImport.job_id.in_(busy or [""]),
                                                            ModelImport.local_path == path))).scalars().all()
    return bool(others)


async def dispose(db: AsyncSession, user: User, import_id: str, data: dict) -> ModelImport:
    imp = await db.get(ModelImport, import_id)
    if imp is None or (user.global_role != "admin" and imp.imported_by != user.id):
        # Non-owners who cannot see the import get 404; a visible but non-owned one would be 403 (A6.7).
        if imp is not None and user.global_role != "admin":
            raise_api_error(status.HTTP_403_FORBIDDEN, "insufficient_role",
                            "Only the owner or an Admin can dispose of the original.")
        raise_api_error(status.HTTP_404_NOT_FOUND, "not_found", "Import not found")
    if not imp.gate_passed:
        raise_api_error(status.HTTP_409_CONFLICT, "safety_gate_not_passed",
                        "The safety gate has not passed; the original stays untouched.")
    if imp.status != "awaiting_disposition":
        raise_api_error(status.HTTP_409_CONFLICT, "resource_in_use", "This import was already finalised.")
    action = data.get("action")
    if action not in ("delete", "keep_move", "keep_in_place"):
        raise_api_error(422, "profile_limit_violation", "action must be delete, keep_move or keep_in_place.")
    original = imp.local_path
    if action != "keep_in_place" and await _original_in_use(db, original):
        raise_api_error(status.HTTP_409_CONFLICT, "resource_in_use",
                        "An active project or job references the original.")

    disposition, archive = "kept_in_place", None
    if action == "delete":
        if not (is_allowed(original) or Path(original).resolve().is_relative_to(staging_dir().resolve())):
            raise_api_error(422, "path_traversal", "The original is outside the library roots.")
        p = Path(original)
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
        disposition = "deleted"
    elif action == "keep_move":
        dest_dir = Path(validate_library_path(data.get("destination_path") or ""))
        dest_dir.mkdir(parents=True, exist_ok=True)
        archive = str(dest_dir / Path(original).name)
        if os.path.exists(archive):
            raise_api_error(status.HTTP_409_CONFLICT, "resource_in_use", "A file with that name is already there.")
        shutil.move(original, archive)
        disposition = "kept_moved"

    row = await db.get(ModelRegistry, imp.model_id) if imp.model_id else await db.get(LoRARegistry, imp.lora_id)
    if row is not None:
        row.original_disposition = disposition
        if archive and hasattr(row, "original_archive_path"):
            row.original_archive_path = archive
    imp.status = "registered"
    if archive:
        imp.local_path = archive
    await db.flush()
    return imp


async def loras_for_imports(db: AsyncSession, imports: list[ModelImport]) -> dict:
    ids = [i.lora_id for i in imports if i.lora_id]
    if not ids:
        return {}
    from backend.models.lora_registry import LoRARegistry

    rows = (await db.execute(select(LoRARegistry).where(LoRARegistry.id.in_(ids)))).scalars().all()
    by_id = {r.id: r for r in rows}
    return {i.id: by_id.get(i.lora_id) for i in imports if i.lora_id}


async def list_imports(db: AsyncSession, user: User, limit: int = 50) -> list[ModelImport]:
    q = select(ModelImport).order_by(ModelImport.created_at.desc()).limit(limit)
    if user.global_role != "admin":
        q = q.where(or_(ModelImport.imported_by == user.id))
    return list((await db.execute(q)).scalars().all())
