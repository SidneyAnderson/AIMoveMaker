import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from backend.config import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    # Configure logging with rotation — PRD Phase 6 requirement
    from backend.logging_config import configure_logging
    configure_logging()
    from loguru import logger
    logger.info(
        "AI Movie Maker starting",
        extra={"environment": settings.ENVIRONMENT},
    )
    # Hardware Profile Service — runs at server startup per PRD §3.3
    try:
        from backend.hardware_profile import get_hardware_profile
        get_hardware_profile()
    except Exception as e:
        logger.warning(f"Hardware profile detection skipped: {e}")
    # Paid connections (owner rule, December 2, 2026): destroy any Vast.ai instance this app created that no running
    # job owns, so a crash or restart cannot leave one billing. Best effort; never blocks startup.
    import asyncio

    async def _reap_paid_orphans():
        try:
            from backend.database import async_session_factory
            from backend.services import paid_services

            async with async_session_factory() as db:
                result = await paid_services.reap_orphans(db)
                await db.commit()
            if result.get("destroyed"):
                logger.warning(f"Startup reap destroyed Vast.ai instances: {result['destroyed']}")
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Vast.ai startup reap skipped: {type(e).__name__}")

    # Model and LoRA descriptions: fill any row that has none (shipped pack text, import metadata, character link).
    # Never overwrites an existing description. Best effort; never blocks startup.
    async def _backfill_descriptions():
        try:
            from backend.database import async_session_factory
            from backend.descriptions import backfill_descriptions

            async with async_session_factory() as db:
                await backfill_descriptions(db)
                await db.commit()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Description backfill skipped: {type(e).__name__}: {e}")

    async def _backfill_lora_ratings():
        """Imported LoRAs not yet rated by the current Civitai rules (card, then source domain) get their rating and
        preview once: never rated ("default"), rated by the old example-image rule ("civitai"), or unrated ("unknown",
        retried in case Civitai was unreachable). User ratings are never touched. Best effort: offline just leaves
        them as they are; the LoRA view can refresh."""
        try:
            from backend.database import async_session_factory
            from backend.models.lora_registry import LoRARegistry
            from backend.models.model_import import ModelImport
            from backend.services import lora_media_service
            from sqlalchemy import select

            async with async_session_factory() as db:
                imported = select(ModelImport.lora_id).where(ModelImport.lora_id.is_not(None))
                rows = (await db.execute(select(LoRARegistry).where(
                    LoRARegistry.is_active == True,  # noqa: E712
                    (LoRARegistry.civitai_id.is_not(None)) | (LoRARegistry.id.in_(imported)),
                    LoRARegistry.rating_source.in_(("default", "civitai", "unknown"))))).scalars().all()
                for lora in rows:
                    if lora.civitai_id or lora.civitai_version_id:
                        result = await lora_media_service.refresh_from_civitai(db, lora)
                    else:
                        src = await lora_media_service.source_url_for(db, lora)
                        result = lora_media_service._apply_domain_or_unrated(lora, src)
                    logger.info(f"LoRA rating backfill {lora.id}: {result.get('status', 'ok')} "
                                f"{result.get('rating', '')} ({result.get('rating_source', '')})")
                await db.commit()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"LoRA rating backfill skipped: {type(e).__name__}")

    if settings.ENVIRONMENT != "test":
        asyncio.get_event_loop().create_task(_reap_paid_orphans())
        await _backfill_descriptions()
        asyncio.get_event_loop().create_task(_backfill_lora_ratings())
    yield
    # Shutdown
    logger.info("AI Movie Maker shutting down")


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title="AI Movie Maker",
        description="End-to-End AI Film Production Platform",
        version="1.0.0",
        lifespan=lifespan,
        docs_url="/docs",
        openapi_url="/openapi.json",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ── API sub-router under /api prefix ────────────────────────────────
    # All REST and WebSocket endpoints are served under /api/* so the
    # frontend (served at /) never collides with API paths.
    api = APIRouter(prefix="/api")

    from backend.routers import (
        assets,
        audio_clips,
        auth,
        batches,
        integrations,
        invites,
        jobs,
        keyframes,
        library,
        lora_registry,
        model_registry,
        notifications,
        oauth,
        project_files,
        projects,
        prompt_history,
        prompts,
        captions,
        characters,
        finishing,
        prompt_templates,
        secrets,
        settings,
        hardware,
        snapshots,
        storyboard,
        timeline,
        tracks,
        users,
        video_clips,
        websockets,
        workflow_profiles,
    )

    api.include_router(auth.router)
    api.include_router(oauth.router)
    api.include_router(invites.router)
    api.include_router(users.router)
    api.include_router(project_files.router)  # before projects: /projects/import is not a project id
    api.include_router(projects.router)
    api.include_router(storyboard.router)
    api.include_router(keyframes.router)
    api.include_router(timeline.router)
    api.include_router(tracks.router)
    api.include_router(video_clips.router)
    api.include_router(audio_clips.router)
    api.include_router(assets.router)
    api.include_router(jobs.router)
    api.include_router(batches.router)
    api.include_router(library.router)  # before model_registry: /models/scan-roots is not a model id
    api.include_router(model_registry.router)
    api.include_router(lora_registry.router)
    api.include_router(integrations.router)
    api.include_router(secrets.router)  # before settings: /settings/secrets is not a setting key
    api.include_router(settings.router)
    api.include_router(snapshots.router)
    api.include_router(notifications.router)
    api.include_router(websockets.router)
    api.include_router(prompt_templates.router)
    api.include_router(prompt_history.router)
    api.include_router(prompts.router)
    api.include_router(captions.router)
    api.include_router(characters.router)
    api.include_router(finishing.router)
    api.include_router(hardware.router)
    api.include_router(workflow_profiles.router)
    from backend.routers import trailer as trailer_router  # trailer features (audio, callouts, script import)

    api.include_router(trailer_router.router)

    @api.get("/health", tags=["Health"])
    async def health():
        """v1.4 A4.6: the process fails its health check while Redis is unreachable."""
        from fastapi.responses import JSONResponse

        from backend.task_dispatch import redis_available

        ok = redis_available()
        return JSONResponse({"status": "ok" if ok else "degraded", "redis": ok,
                             **({} if ok else {"error_code": "redis_unavailable"})},
                            status_code=200 if ok else 503)

    app.include_router(api)

    # ── Static file serving (production) ────────────────────────────────
    # Serve the built frontend from frontend/dist/ when available.
    # In development, Vite dev server handles this instead.
    project_root = Path(__file__).resolve().parent.parent
    dist_dir = project_root / "frontend" / "dist"
    if dist_dir.is_dir():
        from fastapi.responses import FileResponse, JSONResponse

        # Catch-all for SPA — serves index.html for any non-API route
        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str):
            # Never intercept API or docs routes — let them 404 naturally
            if full_path.startswith("api/") or full_path in ("openapi.json",):
                return JSONResponse({"detail": "Not Found"}, status_code=404)
            file_path = dist_dir / full_path
            if full_path and file_path.is_file():
                return FileResponse(file_path)
            return FileResponse(dist_dir / "index.html")

    return app


app = create_app()
