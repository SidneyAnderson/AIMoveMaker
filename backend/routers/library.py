"""Library scan roots and scans (v1.4 A6.4, A12.1).

Mounted before the model registry router so /models/scan-roots and /models/scans are not taken as a model id.
"""
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.user import User
from backend.services import library_service

router = APIRouter(prefix="/models", tags=["Model Library"])


class ScanRootCreate(BaseModel):
    path: str
    visibility_default: str | None = None
    owner_id: str | None = None


class ScanRootResponse(BaseModel):
    id: str
    path: str
    visibility_default: str
    owner_id: str | None = None
    created_by: str
    created_at: datetime
    is_active: bool
    model_config = {"from_attributes": True}


class ScanStart(BaseModel):
    root_id: str | None = None


class FindingResponse(BaseModel):
    id: str
    root_id: str
    relative_path: str  # absolute server paths are not returned
    size_bytes: int | None = None
    detected_layout: str
    role: str | None = None
    quant_format: str | None = None
    tensor_count: int | None = None
    notes: str | None = None
    registered_model_id: str | None = None
    model_config = {"from_attributes": True}


class ImportStart(BaseModel):
    source: str
    civitai_url: str | None = None
    civitai_id: str | None = None
    civitai_version_id: str | None = None
    hf_url: str | None = None        # huggingface.co link (file, folder or repository) or <owner>/<repo>
    hf_filename: str | None = None   # a file or folder in the repository, when hf_url is a bare repository
    hf_revision: str | None = None   # branch, tag or commit when hf_url names none (default main)
    local_path: str | None = None
    target_quant: str | None = None
    target_runtime: str | None = None
    visibility: str | None = None
    name: str | None = None
    display_name: str | None = None
    core_video_model: str | None = None
    lora_compatibility_notes: str | None = None
    h3_partition: str | None = None
    description: str | None = None  # optional; otherwise summarised from the Civitai / Hugging Face text


class ImportDisposition(BaseModel):
    action: str
    destination_path: str | None = None


@router.post("/imports", status_code=status.HTTP_202_ACCEPTED)
async def start_import(body: ImportStart, current_user: Annotated[User, Depends(get_current_active_user)],
                       db: Annotated[AsyncSession, Depends(get_db)]):
    """v1.4 A6.4: 202 {import_id, job_id}; progress on /ws/jobs/{job_id}."""
    from backend.services import import_service

    imp = await import_service.start_import(db, current_user, body.model_dump())
    return {"import_id": imp.id, "job_id": imp.job_id}


@router.get("/imports")
async def list_imports(current_user: Annotated[User, Depends(get_current_active_user)],
                       db: Annotated[AsyncSession, Depends(get_db)]):
    from fastapi.encoders import jsonable_encoder

    from backend.services import import_service

    imports = await import_service.list_imports(db, current_user)
    loras = await import_service.loras_for_imports(db, imports)
    return jsonable_encoder([import_service.import_view(i, loras.get(i.id)) for i in imports])


@router.get("/imports/{import_id}")
async def get_import(import_id: str, current_user: Annotated[User, Depends(get_current_active_user)],
                     db: Annotated[AsyncSession, Depends(get_db)]):
    from fastapi.encoders import jsonable_encoder

    from backend.services import import_service

    imp = await import_service.get_import(db, current_user, import_id)
    loras = await import_service.loras_for_imports(db, [imp])
    return jsonable_encoder(import_service.import_view(imp, loras.get(imp.id)))


@router.post("/imports/{import_id}/disposition")
async def dispose_import(import_id: str, body: ImportDisposition,
                         current_user: Annotated[User, Depends(get_current_active_user)],
                         db: Annotated[AsyncSession, Depends(get_db)]):
    from fastapi.encoders import jsonable_encoder

    from backend.services import import_service

    imp = await import_service.dispose(db, current_user, import_id, body.model_dump())
    loras = await import_service.loras_for_imports(db, [imp])
    return jsonable_encoder(import_service.import_view(imp, loras.get(imp.id)))


@router.get("/scan-roots", response_model=list[ScanRootResponse])
async def list_scan_roots(current_user: Annotated[User, Depends(get_current_active_user)],
                          db: Annotated[AsyncSession, Depends(get_db)]):
    return await library_service.list_roots(db, current_user)


@router.post("/scan-roots", response_model=ScanRootResponse, status_code=status.HTTP_201_CREATED)
async def create_scan_root(body: ScanRootCreate, current_user: Annotated[User, Depends(get_current_active_user)],
                           db: Annotated[AsyncSession, Depends(get_db)]):
    return await library_service.create_root(db, current_user, body.model_dump())


@router.delete("/scan-roots/{root_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_scan_root(root_id: str, current_user: Annotated[User, Depends(get_current_active_user)],
                           db: Annotated[AsyncSession, Depends(get_db)]):
    await library_service.delete_root(db, current_user, root_id)
    return None


@router.post("/scans", status_code=status.HTTP_202_ACCEPTED)
async def start_scan(body: ScanStart, current_user: Annotated[User, Depends(get_current_active_user)],
                     db: Annotated[AsyncSession, Depends(get_db)]):
    job = await library_service.start_scan(db, current_user, body.root_id)
    return {"job_id": job.id}


@router.get("/scans/{job_id}/findings", response_model=list[FindingResponse])
async def list_scan_findings(job_id: str, current_user: Annotated[User, Depends(get_current_active_user)],
                             db: Annotated[AsyncSession, Depends(get_db)]):
    return await library_service.list_findings(db, current_user, job_id)
