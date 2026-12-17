"""Assets router with auth — list, get, upload, download, delete."""
import os
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import get_settings
from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.asset import Asset
from backend.models.user import User
from backend.schemas.assets import AssetListResponse, AssetResponse
from backend.services.asset_service import delete_asset, get_asset, get_asset_path, get_full_render_path, list_assets

router = APIRouter(prefix="/projects/{project_id}/assets", tags=["Assets"])


@router.get("/", response_model=AssetListResponse)
async def list_assets_endpoint(
    project_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    assets, total = await list_assets(db, project_id)
    return AssetListResponse(items=assets, total=total)


@router.post("/", response_model=AssetResponse, status_code=status.HTTP_201_CREATED)
async def upload_asset(
    project_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
    file: UploadFile = File(...),
):
    """Upload a file as a project asset (image, audio, video)."""
    settings = get_settings()
    asset_id = str(uuid.uuid4())

    # Determine asset type from content type
    content_type = file.content_type or "application/octet-stream"
    if content_type.startswith("image/"):
        asset_type = "image"
    elif content_type.startswith("audio/"):
        asset_type = "audio"
    elif content_type.startswith("video/"):
        asset_type = "video"
    else:
        asset_type = "other"

    # Save file
    asset_dir = os.path.join(settings.STORAGE_BASE_PATH, "assets", project_id)
    os.makedirs(asset_dir, exist_ok=True)

    ext = os.path.splitext(file.filename or "file")[1] or ".bin"
    file_path = os.path.join(asset_dir, f"{asset_id}{ext}")

    content = await file.read()
    with open(file_path, "wb") as f:
        f.write(content)

    # Determine subtype from asset type
    subtype_map = {
        "image": "still",
        "audio": "music",
        "video": "clip",
        "other": "export",
    }

    # Create asset record (field names match Asset model exactly)
    asset = Asset(
        id=asset_id,
        project_id=project_id,
        type=asset_type,
        subtype=subtype_map.get(asset_type, "export"),
        storage_path=file_path,
        file_size_bytes=len(content),
        mime_type=content_type,
        label=os.path.basename(file.filename or "")[:255] or None,
    )
    if asset_type == "audio":  # the shot panel's forced-audio row checks the length against the shot and H3's limits
        try:
            from backend.engines import media

            asset.duration_ms = round(media.audio_duration(file_path) * 1000) or None
        except Exception:  # noqa: BLE001 - an unreadable file still uploads; the browser reads its length instead
            pass
    if asset_type == "image":  # record the size, as generated stills do (the face pass checks boxes against it)
        try:
            import io

            from PIL import Image

            with Image.open(io.BytesIO(content)) as im:
                asset.width, asset.height = im.size
        except Exception:  # noqa: BLE001 - an unreadable image still uploads
            pass
    db.add(asset)
    await db.flush()
    from backend.services.asset_library import record_upload

    await db.run_sync(lambda session: record_upload(session, asset))  # asset library: version 1, origin uploaded

    return asset


@router.get("/{asset_id}", response_model=AssetResponse)
async def get_asset_endpoint(
    project_id: str,
    asset_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    return await get_asset(db, asset_id)


@router.delete("/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_asset_endpoint(
    project_id: str,
    asset_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    await delete_asset(db, asset_id)
    return None


@router.get("/{asset_id}/download")
async def download_asset_endpoint(
    project_id: str,
    asset_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    asset = await get_asset(db, asset_id)
    if asset.project_id and asset.project_id != project_id:
        from fastapi import HTTPException

        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found in this project")
    path = await get_asset_path(db, asset_id)
    # Audit item 4: a readable file name with the real extension, so a downloaded export opens (render_ab12cd34.mp4,
    # png_sequence_ab12cd34.zip). Images and clips are served inline, so <img> and <video> tags still work.
    ext = os.path.splitext(str(path))[1] or ""
    stem = "png_sequence" if ext.lower() == ".zip" else (asset.subtype or asset.type or "asset")
    disposition = "attachment" if asset.subtype == "export" else "inline"
    return FileResponse(path, media_type=asset.mime_type, filename=f"{stem}_{asset_id[:8]}{ext}",
                        content_disposition_type=disposition)


@router.get("/{asset_id}/full")
async def download_full_render_endpoint(
    project_id: str,
    asset_id: str,
    current_user: Annotated[User, Depends(get_current_active_user)],
    db: Annotated[AsyncSession, Depends(get_db)],
):
    """The full render of a still that was cut to the project canvas (KEEP_FULL_STILLS), served inline."""
    asset = await get_asset(db, asset_id)
    if asset.project_id and asset.project_id != project_id:
        from fastapi import HTTPException

        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found in this project")
    path = await get_full_render_path(db, asset_id)
    ext = os.path.splitext(path)[1] or ""
    return FileResponse(path, media_type=asset.mime_type, filename=f"still_full_{asset_id[:8]}{ext}",
                        content_disposition_type="inline")
