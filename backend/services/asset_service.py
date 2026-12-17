"""Asset service — list, get, delete, download."""
import os

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.asset import Asset


async def list_assets(
    db: AsyncSession, project_id: str, skip: int = 0, limit: int = 100
) -> tuple[list[Asset], int]:
    count_result = await db.execute(
        select(func.count())
        .select_from(Asset)
        .where(Asset.project_id == project_id)
    )
    total = count_result.scalar() or 0
    result = await db.execute(
        select(Asset)
        .where(Asset.project_id == project_id)
        .order_by(Asset.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(result.scalars().all()), total


async def get_asset(db: AsyncSession, asset_id: str) -> Asset:
    result = await db.execute(select(Asset).where(Asset.id == asset_id))
    asset = result.scalar_one_or_none()
    if asset is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found"
        )
    return asset


def full_render_path(asset) -> str | None:
    """The full render kept beside a still's canvas cut (lineage["full_render"]["file"], in the cut's folder)."""
    name = ((asset.lineage or {}).get("full_render") or {}).get("file")
    if not name or not asset.storage_path or os.path.basename(name) != name:
        return None
    return os.path.join(os.path.dirname(asset.storage_path), name)


async def delete_asset(db: AsyncSession, asset_id: str) -> None:
    asset = await get_asset(db, asset_id)
    # Optionally remove file from disk
    for path in (asset.storage_path, full_render_path(asset)):
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass  # Log but don't fail
    await db.delete(asset)
    await db.flush()


def _allowed_asset_roots() -> list[str]:
    """Where served files may live (audit item 4): the configured storage, the converted library and the import
    staging folder, plus the legacy install locations. Before this, only paths containing /AIMoveMaker/ or under
    /opt/aimoviemaker/ were served, so a checkout in any other folder could not download its own exports."""
    from backend.config import get_settings

    s = get_settings()
    roots = [s.STORAGE_BASE_PATH, s.LIBRARY_STORAGE_DIR, s.IMPORT_STAGING_DIR, "/opt/aimoviemaker"]
    return [os.path.realpath(os.path.expanduser(r)) for r in roots if r]


def _under_allowed_root(real_path: str) -> bool:
    if "/AIMoveMaker/" in real_path:  # legacy rule, kept
        return True
    for root in _allowed_asset_roots():
        try:
            if os.path.commonpath([real_path, root]) == root:
                return True
        except ValueError:  # different drives on Windows
            continue
    return False


async def get_full_render_path(db: AsyncSession, asset_id: str) -> str:
    """The kept full render of a still, path-checked like get_asset_path; 404 when the still has none on disk."""
    asset = await get_asset(db, asset_id)
    path = full_render_path(asset)
    if not path or not os.path.exists(path):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="This still has no full render on disk")
    real_path = os.path.realpath(path)
    if not _under_allowed_root(real_path):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid asset path")
    return real_path


async def get_asset_path(db: AsyncSession, asset_id: str) -> str:
    """Get the file path for download. Validates path safety."""
    asset = await get_asset(db, asset_id)
    if not asset.storage_path or not os.path.exists(asset.storage_path):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Asset file not found on disk",
        )
    # Path traversal prevention
    real_path = os.path.realpath(asset.storage_path)
    if not _under_allowed_root(real_path):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid asset path",
        )
    return real_path
