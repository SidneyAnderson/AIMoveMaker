"""Deleting a project removes every row that belongs to it, and is refused while a job is queued or running.

December 8, 2026: four "running" jobs of a deleted-in-spirit test project were left behind because project delete
only followed the ORM cascades. SQLite does not enforce the foreign keys, so jobs, project characters, overlays, the
mix and prompt history used to stay behind as orphans.
"""
import pytest
from sqlalchemy import func, select

from backend.models.character import Character, CharacterLoRA
from backend.models.job import Job
from backend.models.lora_registry import LoRARegistry
from backend.models.project import Project
from backend.models.prompt_history import PromptHistory
from backend.models.text_overlay import ProjectMix, TextOverlay
from backend.models.timeline import Timeline
from backend.models.track import Track
from backend.models.video_clip import VideoClip
from backend.tests.conftest import act_as, make_user


async def _project(db, user, title):
    project = Project(title=title, created_by=user.id, fps=24, resolution_w=1344, resolution_h=768)
    db.add(project)
    await db.flush()
    return project


async def _filled_project(db, user, lora, title="Test run"):
    project = await _project(db, user, title)
    timeline = Timeline(project_id=project.id)
    db.add(timeline)
    await db.flush()
    track = Track(timeline_id=timeline.id, type="video", name="V1", order=0)
    db.add(track)
    await db.flush()
    clip = VideoClip(track_id=track.id, start_ms=0, end_ms=1000, order=0,
                     lora_stack=[{"lora_id": lora.id, "strength": 1.0}])
    db.add(clip)
    await db.flush()
    character = Character(project_id=project.id, owner_id=user.id, name="Tara", description="Tara")
    db.add(character)
    await db.flush()
    db.add(CharacterLoRA(character_id=character.id, lora_id=lora.id, trigger="TARA", base_model="FLUX.1 Dev"))
    db.add(TextOverlay(project_id=project.id, text="Title", start_ms=0, duration_ms=1000))
    db.add(ProjectMix(project_id=project.id))
    db.add(PromptHistory(user_id=user.id, project_id=project.id, prompt_text="a shot"))
    for status in ("done", "failed"):
        db.add(Job(project_id=project.id, user_id=user.id, type="video_generation",
                   source_entity_type="videoclip", source_entity_id=clip.id, status=status))
    await db.commit()
    return project, clip


async def _count(db, model, project_id):
    column = Project.id if model is Project else model.project_id
    return (await db.execute(select(func.count()).select_from(model).where(column == project_id))).scalar()


@pytest.mark.asyncio
async def test_delete_removes_jobs_characters_overlays_mix_and_history(client, db_session, tmp_path):
    admin = await make_user(db_session)
    lora = LoRARegistry(name="synthetic_h3_lora_1", display_name="synthetic", architecture="minimax_h3",
                        storage_path=str(tmp_path / "s.safetensors"), added_by=admin.id, owner_id=admin.id)
    db_session.add(lora)
    await db_session.commit()
    project, _ = await _filled_project(db_session, admin, lora)
    other, _ = await _filled_project(db_session, admin, lora, title="Keep me")
    pid, other_id, lora_id = project.id, other.id, lora.id
    act_as(admin)

    assert (await client.delete(f"/api/projects/{pid}")).status_code == 204

    assert await _count(db_session, Project, pid) == 0
    for model in (Job, Character, TextOverlay, ProjectMix, PromptHistory):
        assert await _count(db_session, model, pid) == 0, model.__name__
    # The other project keeps all of its rows.
    for model in (Job, Character, TextOverlay, ProjectMix, PromptHistory):
        assert await _count(db_session, model, other_id) >= 1, model.__name__
    # The LoRA row itself stays; only the deleted project's references to it are gone.
    refs = (await client.get(f"/api/loras/{lora_id}/references")).json()
    assert [c["project_id"] for c in refs["characters"]] == [other_id]
    assert refs["blocking"]["shots_and_keyframes"] == 1  # only the kept project's shot


@pytest.mark.asyncio
async def test_delete_is_refused_while_a_job_is_queued_or_running(client, db_session, tmp_path):
    admin = await make_user(db_session)
    lora = LoRARegistry(name="l", display_name="l", architecture="minimax_h3",
                        storage_path=str(tmp_path / "l.safetensors"), added_by=admin.id, owner_id=admin.id)
    db_session.add(lora)
    await db_session.commit()
    project, clip = await _filled_project(db_session, admin, lora)
    running = Job(project_id=project.id, user_id=admin.id, type="video_generation",
                  source_entity_type="videoclip", source_entity_id=clip.id, status="running")
    db_session.add(running)
    await db_session.commit()
    pid, job_id = project.id, running.id
    act_as(admin)

    resp = await client.delete(f"/api/projects/{pid}")
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["error_code"] == "project_has_active_jobs"
    assert [j["id"] for j in detail["detail"]["jobs"]] == [job_id]
    assert await _count(db_session, Project, pid) == 1

    # Cancel through the app, then the delete goes through.
    assert (await client.delete(f"/api/jobs/{job_id}")).status_code == 204
    assert (await client.delete(f"/api/projects/{pid}")).status_code == 204
    assert await _count(db_session, Job, pid) == 0
