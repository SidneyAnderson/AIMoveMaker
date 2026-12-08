"""Project service — CRUD, members, handoffs, state machine, core video model lock (v1.4 A5, v1.5 B2)."""
import os
import shutil
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException, status
from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.api_errors import raise_api_error
from backend.core_video import CORE_VIDEO_MODELS, H3_BASE_VARIANTS, H3_DEFAULT_BASE_VARIANT
from backend.models.asset import Asset
from backend.models.audio_clip import AudioClip
from backend.models.keyframe import Keyframe
from backend.models.track import Track
from backend.models.video_clip import VideoClip
from backend.models.workflow_profile import WorkflowProfile
from backend.services.profile_service import enforce_profile
from backend.models.handoff_record import HandoffRecord
from backend.models.notification import Notification
from backend.models.project import Project
from backend.models.project_member import ProjectMember
from backend.models.storyboard import Storyboard
from backend.models.timeline import Timeline
from backend.models.user import User


# ---------------------------------------------------------------------------
# State machine transitions
# ---------------------------------------------------------------------------
VALID_TRANSITIONS = {
    "draft": ["creative_active"],
    "creative_active": ["pending_handoff"],
    "pending_handoff": ["creative_active", "eng_active"],
    "eng_active": ["pending_return", "completed"],
    "pending_return": ["creative_active", "eng_active"],
    "completed": ["draft"],  # admin reopen
}


def validate_state_transition(current: str, target: str, is_admin: bool) -> None:
    if target not in VALID_TRANSITIONS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unknown project state '{target}'. Allowed: {list(VALID_TRANSITIONS)}",
        )
    if is_admin:
        return  # Admin MAY force any state transition (to a state that exists)
    allowed = VALID_TRANSITIONS.get(current, [])
    if target not in allowed:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cannot transition from '{current}' to '{target}'",
        )


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------

async def list_projects(
    db: AsyncSession, user: User, skip: int = 0, limit: int = 100
) -> tuple[list[Project], int]:
    """List projects the user has access to. Admin sees all."""
    if user.global_role == "admin":
        q = select(Project)
        cq = select(func.count()).select_from(Project)
    else:
        q = (
            select(Project)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(ProjectMember.user_id == user.id)
        )
        cq = (
            select(func.count())
            .select_from(Project)
            .join(ProjectMember, ProjectMember.project_id == Project.id)
            .where(ProjectMember.user_id == user.id)
        )
    total = (await db.execute(cq)).scalar() or 0
    result = await db.execute(q.order_by(Project.created_at.desc()).offset(skip).limit(limit))
    return list(result.scalars().all()), total


# ---------------------------------------------------------------------------
# Core video model lock (PROFILE-01 to PROFILE-05; v1.5 B2)
# ---------------------------------------------------------------------------

async def resolve_core_lock(
    db: AsyncSession, core_video_model: str | None, workflow_profile_id: str | None, h3_base_variant: str | None
) -> tuple[WorkflowProfile, str | None]:
    """Validate a (family, profile, base variant) choice. Returns the profile and the variant to store."""
    if not core_video_model or not workflow_profile_id:
        raise_api_error(status.HTTP_422_UNPROCESSABLE_ENTITY, "core_model_required",
                        "A core video model and a workflow profile are required.")
    if core_video_model not in CORE_VIDEO_MODELS:
        raise_api_error(status.HTTP_422_UNPROCESSABLE_ENTITY, "core_model_required",
                        f"Unsupported core video model '{core_video_model}'. Allowed: {list(CORE_VIDEO_MODELS)}.",
                        {"allowed": list(CORE_VIDEO_MODELS)})
    profile = await db.get(WorkflowProfile, workflow_profile_id)
    if profile is None or profile.core_video_model != core_video_model:
        raise_api_error(status.HTTP_422_UNPROCESSABLE_ENTITY, "profile_model_mismatch",
                        "The workflow profile does not belong to the selected core video model.")
    variant = None
    if core_video_model == "minimax_h3":
        variant = h3_base_variant or H3_DEFAULT_BASE_VARIANT
        if variant not in H3_BASE_VARIANTS:
            raise_api_error(status.HTTP_422_UNPROCESSABLE_ENTITY, "profile_limit_violation",
                            f"Unknown H3 base variant '{variant}'. Allowed: {list(H3_BASE_VARIANTS)}.",
                            {"limit": "h3_base_variant", "allowed": list(H3_BASE_VARIANTS)})
    elif h3_base_variant:
        raise_api_error(status.HTTP_422_UNPROCESSABLE_ENTITY, "profile_limit_violation",
                        "h3_base_variant applies only to minimax_h3 projects.")
    return profile, variant


def _profile_defaults(profile: WorkflowProfile) -> tuple[int, int, int]:
    """fps, width, height: the profile's default canvas, else the first verified size, else the first legal size."""
    fps = (profile.legal_fps or [24])[0]
    legal = list(profile.legal_resolutions or [])
    preferred = next((r for r in legal if r.get("is_default")), None)
    verified = [r for r in legal if r.get("is_verified")]
    first = preferred or (verified[0] if verified else (legal[0] if legal else None))
    return fps, (first or {}).get("width", 1280), (first or {}).get("height", 720)


def require_core_model_assigned(project: Project) -> None:
    """Video generation on an unassigned (pre-Phase 1) project is refused (v1.5 B2-04)."""
    if not project.core_video_model or not project.workflow_profile_id:
        raise_api_error(status.HTTP_409_CONFLICT, "core_model_required",
                        "This project has no core video model yet. An Admin must assign one before video generation.")


async def create_project(db: AsyncSession, admin_id: str, data: dict) -> Project:
    data = dict(data)
    profile, variant = await resolve_core_lock(
        db, data.pop("core_video_model", None), data.pop("workflow_profile_id", None),
        data.pop("h3_base_variant", None))
    d_fps, d_w, d_h = _profile_defaults(profile)
    data["fps"] = data.get("fps") or d_fps
    data["resolution_w"] = data.get("resolution_w") or d_w
    data["resolution_h"] = data.get("resolution_h") or d_h
    enforce_profile(profile, width=data["resolution_w"], height=data["resolution_h"], fps=data["fps"])

    project = Project(created_by=admin_id, core_video_model=profile.core_video_model,
                      workflow_profile_id=profile.id, h3_base_variant=variant, **data)
    db.add(project)
    await db.flush()

    # Auto-create storyboard and timeline per PRD (one per project)
    storyboard = Storyboard(project_id=project.id, created_by=admin_id)
    timeline = Timeline(
        project_id=project.id,
        fps=project.fps,
        resolution_w=project.resolution_w,
        resolution_h=project.resolution_h,
    )
    db.add(storyboard)
    db.add(timeline)
    await db.flush()
    await db.refresh(project, attribute_names=["workflow_profile"])
    return project


async def get_project(db: AsyncSession, project_id: str) -> Project:
    result = await db.execute(select(Project).where(Project.id == project_id))
    project = result.scalar_one_or_none()
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    return project


async def update_project(db: AsyncSession, project: Project, data: dict, is_admin: bool) -> Project:
    # v1.4 A5.4: the family and profile are immutable in place; change them by cloning.
    if "core_video_model" in data or "workflow_profile_id" in data:
        raise_api_error(status.HTTP_409_CONFLICT, "core_model_immutable",
                        "The core video model and workflow profile cannot be changed. Clone the project instead.")
    if data.get("h3_base_variant") is not None:
        if project.core_video_model != "minimax_h3":
            raise_api_error(status.HTTP_422_UNPROCESSABLE_ENTITY, "profile_limit_violation",
                            "h3_base_variant applies only to minimax_h3 projects.")
        if data["h3_base_variant"] not in H3_BASE_VARIANTS:
            raise_api_error(status.HTTP_422_UNPROCESSABLE_ENTITY, "profile_limit_violation",
                            f"Unknown H3 base variant. Allowed: {list(H3_BASE_VARIANTS)}.")
    if project.workflow_profile_id and any(data.get(k) is not None for k in ("fps", "resolution_w", "resolution_h")):
        profile = await db.get(WorkflowProfile, project.workflow_profile_id)
        enforce_profile(profile, fps=data.get("fps") or project.fps,
                        width=data.get("resolution_w") or project.resolution_w,
                        height=data.get("resolution_h") or project.resolution_h)
    if "state" in data and data["state"] is not None:
        validate_state_transition(project.state, data["state"], is_admin)
    for key, value in data.items():
        if value is not None and hasattr(project, key):
            setattr(project, key, value)
    await db.flush()
    await db.refresh(project, attribute_names=["workflow_profile"])
    return project


async def assign_core_model(db: AsyncSession, project: Project, data: dict) -> Project:
    """One-time assignment of a family to a project created before Phase 1 (v1.5 B2-04)."""
    if project.core_video_model is not None:
        raise_api_error(status.HTTP_409_CONFLICT, "core_model_immutable",
                        "This project already has a core video model. Clone the project to change it.")
    profile, variant = await resolve_core_lock(
        db, data.get("core_video_model"), data.get("workflow_profile_id"), data.get("h3_base_variant"))
    enforce_profile(profile, fps=project.fps, width=project.resolution_w, height=project.resolution_h)
    project.core_video_model = profile.core_video_model
    project.workflow_profile_id = profile.id
    project.h3_base_variant = variant
    await db.flush()
    await db.refresh(project, attribute_names=["workflow_profile"])
    return project


def _copy_columns(obj, skip: set[str]) -> dict:
    return {c.key: getattr(obj, c.key) for c in obj.__table__.columns if c.key not in skip}


async def _copy_asset(db: AsyncSession, asset_id: str | None, project_id: str, cache: dict) -> str | None:
    """Copy an input asset (and its file) into the clone. Each project owns its files: deleting an asset removes
    the file (asset_service.delete_asset), so the clone never shares a file with the source."""
    if not asset_id:
        return None
    if asset_id in cache:
        return cache[asset_id]
    src = await db.get(Asset, asset_id)
    if src is None or not src.storage_path or not os.path.exists(src.storage_path):
        cache[asset_id] = None
        return None
    new_id = str(uuid.uuid4())
    root, ext = os.path.splitext(src.storage_path)
    new_path = os.path.join(os.path.dirname(src.storage_path), f"{new_id}{ext}")
    shutil.copy2(src.storage_path, new_path)
    db.add(Asset(id=new_id, project_id=project_id, storage_path=new_path,
                 **_copy_columns(src, {"id", "project_id", "storage_path", "created_at", "job_id"})))
    cache[asset_id] = new_id
    return new_id


async def clone_project(db: AsyncSession, admin_id: str, source: Project, data: dict) -> Project:
    """v1.4 PROFILE-05: copy storyboard and timeline metadata into a new project with the requested lock.

    Video outputs are not carried over: cloned clips are 'unrendered' with output, job and source-video references
    cleared. Image and audio inputs (keyframe stills, reference images, first/last frames, forced audio) are copied
    with their files. Members are not copied; the Admin assigns them on the new project.
    """
    new = await create_project(db, admin_id, {
        "title": data["title"], "description": source.description,
        "global_negative_prompt": source.global_negative_prompt,
        "core_video_model": data.get("core_video_model"), "workflow_profile_id": data.get("workflow_profile_id"),
        "h3_base_variant": data.get("h3_base_variant"),
        "fps": data.get("fps") or source.fps,
        "resolution_w": data.get("resolution_w") or source.resolution_w,
        "resolution_h": data.get("resolution_h") or source.resolution_h,
    })
    assets: dict = {}

    src_sb = (await db.execute(select(Storyboard).where(Storyboard.project_id == source.id))).scalar_one_or_none()
    new_sb = (await db.execute(select(Storyboard).where(Storyboard.project_id == new.id))).scalar_one()
    if src_sb:
        kfs = (await db.execute(select(Keyframe).where(Keyframe.storyboard_id == src_sb.id))).scalars().all()
        for kf in kfs:
            row = _copy_columns(kf, {"id", "storyboard_id", "created_at", "updated_at"})
            row["selected_asset_id"] = await _copy_asset(db, kf.selected_asset_id, new.id, assets)
            row["cn_control_asset_id"] = await _copy_asset(db, kf.cn_control_asset_id, new.id, assets)
            row["candidate_asset_ids"] = [a for a in [await _copy_asset(db, c, new.id, assets)
                                                      for c in (kf.candidate_asset_ids or [])] if a]
            db.add(Keyframe(storyboard_id=new_sb.id, **row))

    src_tl = (await db.execute(select(Timeline).where(Timeline.project_id == source.id))).scalar_one_or_none()
    new_tl = (await db.execute(select(Timeline).where(Timeline.project_id == new.id))).scalar_one()
    if src_tl:
        new_tl.duration_ms = src_tl.duration_ms
        tracks = (await db.execute(select(Track).where(Track.timeline_id == src_tl.id))).scalars().all()
        for tr in tracks:
            new_track = Track(timeline_id=new_tl.id, **_copy_columns(tr, {"id", "timeline_id"}))
            db.add(new_track)
            await db.flush()
            for vc in (await db.execute(select(VideoClip).where(VideoClip.track_id == tr.id))).scalars().all():
                row = _copy_columns(vc, {"id", "track_id", "created_at", "updated_at"})
                row.update(render_state="unrendered", output_asset_id=None, output_audio_asset_id=None,
                           job_id=None, source_asset_id=None, model_id=None)
                for col in ("first_frame_asset_id", "last_frame_asset_id", "force_audio_asset_id",
                            "cn_control_asset_id"):
                    row[col] = await _copy_asset(db, getattr(vc, col), new.id, assets)
                row["reference_asset_ids"] = [a for a in [await _copy_asset(db, r, new.id, assets)
                                                          for r in (vc.reference_asset_ids or [])] if a]
                db.add(VideoClip(track_id=new_track.id, **row))
            for ac in (await db.execute(select(AudioClip).where(AudioClip.track_id == tr.id))).scalars().all():
                row = _copy_columns(ac, {"id", "track_id", "created_at", "updated_at"})
                row.update(render_state="unrendered", output_asset_id=None, job_id=None, sync_to_asset_id=None)
                db.add(AudioClip(track_id=new_track.id, **row))
    await db.flush()
    logger.info("Project cloned", extra={"source_project": source.id, "new_project": new.id,
                                         "copied_assets": sum(1 for v in assets.values() if v)})
    return new


ACTIVE_JOB_STATES = ("queued", "running")


async def delete_project(db: AsyncSession, project_id: str) -> None:
    """Delete a project and every row that belongs to it.

    The ORM cascades cover the storyboard, timeline, assets, snapshots, handoffs, batches and members. Jobs,
    project characters, text overlays, the mix, prompt history and notifications only point at the project, and
    SQLite does not enforce the foreign keys, so they are removed here; otherwise they stay behind as orphans
    (four stale "running" jobs on December 8, 2026). Asset files on disk are left alone.
    A project with a queued or running job is refused: a worker could still write into it.
    """
    from sqlalchemy import delete as sa_delete

    from backend.models.character import Character, CharacterLoRA
    from backend.models.job import Job
    from backend.models.prompt_history import PromptHistory
    from backend.models.text_overlay import ProjectMix, TextOverlay

    project = await get_project(db, project_id)
    active = (await db.execute(
        select(Job.id, Job.type).where(Job.project_id == project_id, Job.status.in_(ACTIVE_JOB_STATES))
    )).all()
    if active:
        raise_api_error(
            status.HTTP_409_CONFLICT, "project_has_active_jobs",
            f"This project has {len(active)} queued or running job(s). Cancel them first, then delete the project.",
            {"jobs": [{"id": j.id, "type": j.type} for j in active]},
        )

    character_ids = select(Character.id).where(Character.project_id == project_id)
    await db.execute(sa_delete(CharacterLoRA).where(CharacterLoRA.character_id.in_(character_ids)))
    await db.execute(sa_delete(Character).where(Character.project_id == project_id))
    for model in (Job, TextOverlay, ProjectMix, PromptHistory, Notification):
        await db.execute(sa_delete(model).where(model.project_id == project_id))
    await db.delete(project)
    await db.flush()


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------

async def list_members(
    db: AsyncSession, project_id: str
) -> tuple[list[ProjectMember], int]:
    result = await db.execute(
        select(ProjectMember).where(ProjectMember.project_id == project_id)
    )
    members = list(result.scalars().all())
    return members, len(members)


async def add_member(
    db: AsyncSession, project_id: str, user_id: str, role: str, admin_id: str
) -> ProjectMember:
    # Verify project exists
    await get_project(db, project_id)

    # Check role constraints: exactly 1 creative, exactly 1 engineer per project
    if role in ("creative", "engineer"):
        existing = await db.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id,
                ProjectMember.role == role,
            )
        )
        if existing.scalar_one_or_none():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Project already has a {role} assigned",
            )

    # Check user not already a member
    dup = await db.execute(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user_id,
        )
    )
    if dup.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="User is already a member of this project",
        )

    member = ProjectMember(
        project_id=project_id,
        user_id=user_id,
        role=role,
        assigned_by=admin_id,
    )
    db.add(member)
    await db.flush()
    return member


async def remove_member(db: AsyncSession, project_id: str, user_id: str) -> None:
    result = await db.execute(
        select(ProjectMember).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == user_id,
        )
    )
    member = result.scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Member not found")
    await db.delete(member)
    await db.flush()


# ---------------------------------------------------------------------------
# Handoffs
# ---------------------------------------------------------------------------

async def list_handoffs(
    db: AsyncSession, project_id: str
) -> tuple[list[HandoffRecord], int]:
    result = await db.execute(
        select(HandoffRecord)
        .where(HandoffRecord.project_id == project_id)
        .order_by(HandoffRecord.initiated_at.desc())
    )
    handoffs = list(result.scalars().all())
    return handoffs, len(handoffs)


async def create_handoff(
    db: AsyncSession, project_id: str, user_id: str, direction: str, notes: str | None
) -> HandoffRecord:
    project = await get_project(db, project_id)

    # Validate direction against current state
    if direction == "creative_to_eng" and project.state != "creative_active":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project must be in 'creative_active' state to submit handoff",
        )
    if direction == "eng_to_creative" and project.state != "eng_active":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Project must be in 'eng_active' state to request return",
        )

    handoff = HandoffRecord(
        project_id=project_id,
        direction=direction,
        initiated_by=user_id,
        notes=notes,
    )
    db.add(handoff)

    # Transition state
    if direction == "creative_to_eng":
        project.state = "pending_handoff"
    else:
        project.state = "pending_return"

    await db.flush()

    # Advanced notification hook for handoff (medium item as advanced feature)
    try:
        from backend.models.project_member import ProjectMember
        from backend.models.user import User
        from backend.services.notification_service import send_notification_to_user

        target_role = "engineer" if direction == "creative_to_eng" else "creative"

        members = await db.execute(
            select(ProjectMember).where(
                ProjectMember.project_id == project_id,
                ProjectMember.role == target_role
            )
        )
        for member in members.scalars():
            target_user = await db.get(User, member.user_id)
            if target_user:
                await send_notification_to_user(
                    db,
                    target_user,
                    "handoff_request" if direction == "creative_to_eng" else "return_request",
                    project_id,
                    {
                        "handoff_id": handoff.id,
                        "initiated_by": user_id,
                        "direction": direction,
                        "notes": notes,
                    },
                )
    except Exception as e:
        logger.warning(f"Failed to send handoff notification: {e}")

    return handoff


async def accept_handoff(db: AsyncSession, handoff_id: str, user_id: str) -> HandoffRecord:
    result = await db.execute(select(HandoffRecord).where(HandoffRecord.id == handoff_id))
    handoff = result.scalar_one_or_none()
    if handoff is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Handoff not found")
    if handoff.accepted_by is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Handoff already resolved")

    handoff.accepted_by = user_id
    handoff.accepted_at = datetime.now(timezone.utc)

    # Transition project state
    project = await get_project(db, handoff.project_id)
    if handoff.direction == "creative_to_eng":
        project.state = "eng_active"
    else:
        project.state = "creative_active"

    await db.flush()

    # Auto-create tiered snapshot on handoff (low item polish)
    try:
        from backend.services.snapshot_service import create_snapshot
        await create_snapshot(db, project_id, user_id, "auto_event", tier="handoff", label=f"Handoff {handoff.id[:8]}")
    except Exception:
        pass  # Non-fatal

    return handoff


async def decline_handoff(db: AsyncSession, handoff_id: str) -> HandoffRecord:
    result = await db.execute(select(HandoffRecord).where(HandoffRecord.id == handoff_id))
    handoff = result.scalar_one_or_none()
    if handoff is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Handoff not found")
    if handoff.accepted_by is not None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Handoff already resolved")

    # Revert project state
    project = await get_project(db, handoff.project_id)
    if handoff.direction == "creative_to_eng":
        project.state = "creative_active"
    else:
        project.state = "eng_active"

    # Mark as declined by setting accepted_at without accepted_by (convention)
    handoff.accepted_at = datetime.now(timezone.utc)
    await db.flush()
    return handoff
