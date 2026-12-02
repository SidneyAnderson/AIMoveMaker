"""Integration routers — Civitai, HuggingFace, Vast.ai search/offers."""
from typing import Annotated

from fastapi import APIRouter, Depends

from sqlalchemy.ext.asyncio import AsyncSession

from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.user import User
from backend.schemas.integrations import (
    CivitaiSearchResponse,
    HuggingFaceSearchResponse,
    VastaiOffersResponse,
)

router = APIRouter(prefix="/integrations", tags=["Integrations"])


@router.get("/civitai/search", response_model=CivitaiSearchResponse)
async def search_civitai(
    current_user: Annotated[User, Depends(get_current_active_user)],
    query: str = "",
    type: str = "",
    page: int = 1,
):
    """Search Civitai for models and LoRAs."""
    return CivitaiSearchResponse(results=[], total=0, page=page)


@router.get("/huggingface/search", response_model=HuggingFaceSearchResponse)
async def search_huggingface(
    current_user: Annotated[User, Depends(get_current_active_user)],
    query: str = "",
    type: str = "",
):
    """Search HuggingFace for models."""
    return HuggingFaceSearchResponse(results=[], total=0)


@router.get("/vastai/offers", response_model=VastaiOffersResponse)
async def get_vastai_offers(
    current_user: Annotated[User, Depends(get_current_active_user)],
    min_vram_mb: int = 0,
    max_price_per_hr: float = 10.0,
    est_minutes: float = 15.0,
):
    """Top 3 Vast.ai offers with at least `min_vram_mb`, cheapest first (v1 6.4.1, 9.5). `est_minutes` gives each
    offer an estimated cost; the estimate is the hourly rate times the estimated duration, and actual cost may vary."""
    import asyncio

    from backend import secrets_store
    from backend.api_errors import raise_api_error
    from backend.integrations import vastai_vm as vm

    from backend.config import get_settings

    s = get_settings()
    key, _ = secrets_store.resolve("VASTAI_API_KEY", None)
    names = [n.strip() for n in s.VASTAI_GPU_NAMES.split(",") if n.strip()]
    try:
        offers = await asyncio.to_thread(lambda: vm.VastClient(key or "").search_offers(
            max(min_vram_mb, 1), limit=3, gpu_names=names or None, min_reliability=s.VASTAI_MIN_RELIABILITY,
            min_disk_gb=s.VASTAI_DISK_GB, verified_only=s.VASTAI_VERIFIED_ONLY,
            min_inet_down_mbps=s.VASTAI_MIN_INET_DOWN_MBPS))
    except vm.VastError as exc:
        raise_api_error(409 if exc.error_code == "vastai_not_configured" else 503, exc.error_code, exc.message)
    items = []
    for o in offers:
        if o.hourly_with_disk(s.VASTAI_DISK_GB) > max_price_per_hr:
            continue
        d = o.as_dict()
        # About 50 GB reach the instance for an H3 shot (39 GB of checkpoints uploaded, 10.5 GB from Hugging Face).
        d["price_per_hr_usd"] = round(o.hourly_with_disk(s.VASTAI_DISK_GB), 4)   # the rate the instance will bill
        d["estimated_cost_usd"] = o.estimate_usd(est_minutes, gb_in=50.0, gb_out=0.1, disk_gb=s.VASTAI_DISK_GB)
        items.append(d)
    return {"offers": items, "total": len(items), "estimate_disclaimer": vm.COST_DISCLAIMER}


@router.get("/paid-connections")
async def paid_connections(current_user: Annotated[User, Depends(get_current_active_user)],
                           db: Annotated[AsyncSession, Depends(get_db)]):
    """Every paid online connection that exists right now (Vast.ai instances), with its rate and cost so far. The UI
    shows a banner while this list is not empty."""
    from backend.api_errors import raise_api_error
    from backend.integrations.vastai_vm import VastError
    from backend.services import paid_services

    try:
        return await paid_services.list_connections(db)
    except VastError as exc:
        raise_api_error(503, exc.error_code, exc.message)


@router.post("/vastai/instances/{instance_id}/terminate")
async def terminate_vastai_instance(instance_id: str,
                                    current_user: Annotated[User, Depends(get_current_active_user)],
                                    db: Annotated[AsyncSession, Depends(get_db)]):
    """Destroy a Vast.ai instance now so it stops charging. Admin, or the user whose job is using it."""
    from sqlalchemy import select

    from backend.api_errors import raise_api_error
    from backend.integrations.vastai_vm import VastError
    from backend.models.job import Job
    from backend.services import paid_services

    job = (await db.execute(select(Job).where(Job.vastai_instance_id == instance_id))).scalars().first()
    if current_user.global_role != "admin" and (job is None or job.user_id != current_user.id):
        raise_api_error(403, "insufficient_role", "Only an Admin or the job's owner can terminate this instance.")
    try:
        result = await paid_services.terminate(db, instance_id)
    except VastError as exc:
        raise_api_error(503, exc.error_code, exc.message)
    if not result["destroyed"]:
        raise_api_error(503, "vastai_unavailable",
                        "The instance could not be confirmed destroyed. Destroy it in the Vast.ai console.", result)
    return result


@router.post("/vastai/reap")
async def reap_vastai_orphans(current_user: Annotated[User, Depends(get_current_active_user)],
                              db: Annotated[AsyncSession, Depends(get_db)]):
    """Admin: destroy instances this app created that no running job owns."""
    from backend.api_errors import raise_api_error
    from backend.integrations.vastai_vm import VastError
    from backend.services import paid_services

    if current_user.global_role != "admin":
        raise_api_error(403, "insufficient_role", "Only an Admin can reap Vast.ai instances.")
    try:
        return await paid_services.reap_orphans(db)
    except VastError as exc:
        raise_api_error(503, exc.error_code, exc.message)
