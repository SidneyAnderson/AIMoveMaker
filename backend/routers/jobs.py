"""Jobs router with auth.

Phase 1 (v1.4 A19 CORE-06, A19.4): jobs expose `core_operation` to everyone; `route_trace` (the internal route) is
returned only to Admin and the project's Engineer.
"""
from typing import Annotated

from fastapi import APIRouter, Depends, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.user import User
from backend.schemas.jobs import JobCreate, JobListResponse, JobResponse
from backend.services.job_service import cancel_job, create_job, get_job, list_jobs
from backend.services.routing_service import can_see_internal_routes

router = APIRouter(prefix="/jobs", tags=["Jobs"])


async def _job_payload(db: AsyncSession, user: User, job, cache: dict | None = None) -> dict:
    data = JobResponse.model_validate(job).model_dump()
    cache = {} if cache is None else cache
    if job.project_id not in cache:
        cache[job.project_id] = await can_see_internal_routes(db, user, job.project_id)
    if not cache[job.project_id]:
        data.pop("route_trace", None)
    from backend.services.job_progress import progress_fields

    data.update(progress_fields(job))
    return jsonable_encoder(data)


@router.get("/", response_model=JobListResponse)
async def list_jobs_endpoint(
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    project_id: str | None = None,
    status_filter: str | None = None,
    type_filter: str | None = None,
):
    jobs, total = await list_jobs(db, project_id=project_id, status_filter=status_filter, type_filter=type_filter)
    cache: dict = {}
    items = [await _job_payload(db, current_user, j, cache) for j in jobs]
    return JSONResponse({"items": items, "total": total, "page": 1, "page_size": 100, "pages": 1})


@router.post("/", response_model=JobResponse, status_code=status.HTTP_201_CREATED)
async def create_job_endpoint(
    body: JobCreate,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    job = await create_job(db, current_user.id, body.model_dump())
    return JSONResponse(await _job_payload(db, current_user, job), status_code=status.HTTP_201_CREATED)


@router.get("/{job_id}", response_model=JobResponse)
async def get_job_endpoint(
    job_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return JSONResponse(await _job_payload(db, current_user, await get_job(db, job_id)))


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_job_endpoint(
    job_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    await cancel_job(db, job_id, current_user.id, is_admin=(current_user.global_role == "admin"))
    return None
