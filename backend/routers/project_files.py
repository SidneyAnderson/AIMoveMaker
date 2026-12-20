"""Asset library, project save/load bundles and incremental re-render (owner request, December 7, 2026).

Projects already persist on the server as they are edited (every change is a database write), so reopening the app
resumes where it was left. These routes add:

- /projects/{id}/asset-library: browse, filter and reuse every project file, with versions and lineage.
- /projects/{id}/bundle (Save As / Export Project) and /projects/import (Load / Import Project): a portable zip.
- /projects/{id}/save-as: a full copy of the project, assets included, through the same bundle code.
- /projects/{id}/shots/status and /projects/{id}/rerender: which shots are stale, and a re-render that regenerates
  only those, reuses the other clips and re-assembles the export.
"""
from __future__ import annotations

import os
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from backend.api_errors import raise_api_error
from backend.config import get_settings
from backend.database import get_db
from backend.dependencies import get_current_active_user
from backend.models.asset import Asset
from backend.models.user import User
from backend.services import asset_library as lib
from backend.services import incremental_render as inc
from backend.services import project_bundle as bundle
from backend.services.project_service import get_project

router = APIRouter(tags=["Project files"])

UserDep = Annotated[User, Depends(get_current_active_user)]
DbDep = Annotated[AsyncSession, Depends(get_db)]


def _bundle_error(exc: bundle.BundleError):
    raise_api_error(exc.status, exc.code, exc.message, exc.detail or None)


# --------------------------------------------------------------------------- asset library

@router.get("/projects/{project_id}/asset-library")
async def list_library(project_id: str, current_user: UserDep, db: DbDep,
                       type: str | None = Query(None), subtype: str | None = Query(None),
                       entity_type: str | None = Query(None), entity_id: str | None = Query(None),
                       q: str | None = Query(None), latest_only: bool = Query(False)):
    await get_project(db, project_id)
    items = await db.run_sync(lambda s: lib.list_library(s, project_id, asset_type=type, subtype=subtype,
                                                         entity_type=entity_type, entity_id=entity_id, q=q,
                                                         latest_only=latest_only))
    return {"items": items, "total": len(items)}


@router.get("/projects/{project_id}/asset-library/{asset_id}/lineage")
async def asset_lineage(project_id: str, asset_id: str, current_user: UserDep, db: DbDep):
    chain = await db.run_sync(lambda s: lib.lineage_chain(s, project_id, asset_id))
    if not chain:
        raise_api_error(404, "not_found", "Asset not found in this project.")
    return chain


class AssetPatch(BaseModel):
    label: str | None = None


@router.patch("/projects/{project_id}/asset-library/{asset_id}")
async def label_asset(project_id: str, asset_id: str, body: AssetPatch, current_user: UserDep, db: DbDep):
    asset = await db.get(Asset, asset_id)
    if asset is None or asset.project_id != project_id:
        raise_api_error(404, "not_found", "Asset not found in this project.")
    asset.label = (body.label or "").strip()[:255] or None
    await db.flush()
    return lib.asset_dict(asset)


@router.get("/projects/{project_id}/asset-library/{asset_id}/thumbnail")
async def asset_thumbnail(project_id: str, asset_id: str, current_user: UserDep, db: DbDep):
    asset = await db.get(Asset, asset_id)
    if asset is None or asset.project_id != project_id:
        raise_api_error(404, "not_found", "Asset not found in this project.")
    path = await db.run_sync(lambda s: lib.thumbnail_path(s, s.get(Asset, asset_id)))
    if not path:
        raise_api_error(404, "thumbnail_unavailable", "No thumbnail for this asset.")
    return FileResponse(path, media_type="image/jpeg")


class UseBody(BaseModel):
    slot: Literal["keyframe_still", "shot_first_frame", "shot_last_frame", "shot_source", "shot_output",
                  "shot_reference", "audio_clip"]
    target_id: str
    restore_inputs: bool = True


@router.post("/projects/{project_id}/asset-library/{asset_id}/use")
async def use_asset(project_id: str, asset_id: str, body: UseBody, current_user: UserDep, db: DbDep):
    try:
        result = await db.run_sync(lambda s: lib.use_asset(s, project_id, asset_id, body.slot, body.target_id,
                                                           restore_inputs=body.restore_inputs))
    except lib.UseError as exc:
        raise_api_error(exc.status, exc.code, exc.message, exc.detail or None)
    return result


# --------------------------------------------------------------------------- save / load

@router.get("/projects/{project_id}/bundle")
async def export_bundle(project_id: str, current_user: UserDep, db: DbDep):
    """Save As / Export Project: a zip with manifest.json and every asset file."""
    project = await get_project(db, project_id)
    out = os.path.join(bundle.bundle_dir(), f"{project_id}-{os.getpid()}-{id(db)}.aimm.zip")
    try:
        await db.run_sync(lambda s: bundle.write_bundle(s, project_id, out))
    except bundle.BundleError as exc:
        _bundle_error(exc)
    return FileResponse(out, media_type="application/zip", filename=bundle.safe_filename(project.title),
                        background=BackgroundTask(bundle.cleanup, out))


@router.post("/projects/import", status_code=201)
async def import_bundle(current_user: UserDep, db: DbDep, file: UploadFile = File(...),
                        title: str | None = Form(None)):
    """Load / Import Project: restore a bundle as a new project, assets included."""
    limit = get_settings().BUNDLE_MAX_BYTES
    path = None
    try:
        path = bundle.save_upload_to_temp([], limit)
        total = 0
        with open(path, "ab") as out:
            while chunk := await file.read(1 << 20):
                total += len(chunk)
                if total > limit:  # refused while streaming, before the whole upload is on disk
                    raise bundle.BundleError(413, "bundle_too_large",
                                             "The bundle is larger than this Movie Maker accepts.", {"limit": limit})
                out.write(chunk)
        result = await db.run_sync(lambda s: bundle.import_bundle(s, path, current_user.id, title=title))
    except bundle.BundleError as exc:
        _bundle_error(exc)
    finally:
        if path:
            bundle.cleanup(path)
    result.pop("id_map", None)
    return JSONResponse(result, status_code=201)


class SaveAsBody(BaseModel):
    title: str


@router.post("/projects/{project_id}/save-as", status_code=201)
async def save_as(project_id: str, body: SaveAsBody, current_user: UserDep, db: DbDep):
    """Save As inside the app: a full copy (rows, versions, lineage and files) under a new title."""
    await get_project(db, project_id)
    out = os.path.join(bundle.bundle_dir(), f"saveas-{project_id}-{id(db)}.aimm.zip")
    try:
        await db.run_sync(lambda s: bundle.write_bundle(s, project_id, out))
        result = await db.run_sync(lambda s: bundle.import_bundle(s, out, current_user.id,
                                                                  title=body.title.strip()[:255] or None))
    except bundle.BundleError as exc:
        _bundle_error(exc)
    finally:
        bundle.cleanup(out)
    result.pop("id_map", None)
    return JSONResponse(result, status_code=201)


# --------------------------------------------------------------------------- incremental re-render

@router.get("/projects/{project_id}/shots/status")
async def shots_status(project_id: str, current_user: UserDep, db: DbDep):
    await get_project(db, project_id)
    return await db.run_sync(lambda s: inc.project_status(s, project_id))


class RerenderBody(BaseModel):
    resolution: Literal["1280x720", "1920x1080", "2560x1440", "3840x2160", "1024x576", "1344x768"] = "1920x1080"
    fps: Literal[24, 25, 30] = 24
    native_audio_rate: bool = False
    export_format: Literal["mp4", "png_sequence"] = "mp4"
    upscale: Literal["none", "relayvsr"] = "none"  # v1.5 B11-09: RelayVSR X2 for an export larger than the project
    shot_ids: list[str] | None = None
    include_unrendered: bool = True
    dry_run: bool = False


@router.post("/projects/{project_id}/rerender", status_code=202)
async def rerender(project_id: str, body: RerenderBody, current_user: UserDep, db: DbDep):
    from backend.services.rerender_service import start_rerender

    await get_project(db, project_id)
    render = body.model_dump(include={"resolution", "fps", "native_audio_rate", "export_format", "upscale"})
    plan = await start_rerender(db, current_user, project_id, render=render, shot_ids=body.shot_ids,
                                include_unrendered=body.include_unrendered, dry_run=body.dry_run)
    return JSONResponse(plan, status_code=202)


@router.get("/projects/{project_id}/rerender")
async def rerender_status(project_id: str, current_user: UserDep, db: DbDep):
    """The last re-render plan. Reading it also advances it (queues the re-assembly once every shot is done), so a
    lost finalize task cannot strand a plan."""
    await get_project(db, project_id)
    plan = await db.run_sync(lambda s: inc.finalize_plan(s, project_id))
    return plan or {"status": "none"}
