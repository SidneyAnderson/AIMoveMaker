"""Deleting a LoRA (refused while referenced) and merging duplicate LoRA rows. Registry rows only."""
import pytest
from sqlalchemy import select

from backend.models.character import Character, CharacterLoRA
from backend.models.lora_registry import LoRARegistry
from backend.models.project import Project
from backend.models.timeline import Timeline
from backend.models.track import Track
from backend.models.video_clip import VideoClip
from backend.tests.conftest import act_as, make_user


async def _lora(db, owner, name, path, **kw):
    row = LoRARegistry(name=name, display_name=name, architecture="flux1_dev", storage_path=str(path),
                       added_by=owner.id, owner_id=owner.id, **kw)
    db.add(row)
    await db.commit()
    return row


async def _clip_with_lora(db, user, lora_id):
    project = Project(title="P", created_by=user.id, fps=24, resolution_w=1344, resolution_h=768)
    db.add(project)
    await db.flush()
    timeline = Timeline(project_id=project.id)
    db.add(timeline)
    await db.flush()
    track = Track(timeline_id=timeline.id, type="video", name="V1", order=0)
    db.add(track)
    await db.flush()
    clip = VideoClip(track_id=track.id, start_ms=0, end_ms=1000, order=0,
                     lora_stack=[{"lora_id": lora_id, "strength": 1.0}])
    db.add(clip)
    await db.commit()
    return clip


async def _character_link(db, user, name, lora, keeper=True):
    character = Character(owner_id=user.id, name=name, description=name)
    db.add(character)
    await db.flush()
    link = CharacterLoRA(character_id=character.id, lora_id=lora.id, trigger=name.upper(), is_keeper=keeper,
                         base_model="FLUX.1 Dev")
    db.add(link)
    await db.commit()
    return character, link


@pytest.mark.asyncio
async def test_delete_removes_unreferenced_row_and_keeps_the_file(client, db_session, tmp_path):
    admin = await make_user(db_session)
    f = tmp_path / "synthetic.safetensors"
    f.write_bytes(b"weights")
    lora = await _lora(db_session, admin, "synthetic_h3_lora_1", f)
    act_as(admin)
    refs = (await client.get(f"/api/loras/{lora.id}/references")).json()
    assert refs["can_delete"] is True
    assert (await client.delete(f"/api/loras/{lora.id}")).status_code == 204
    await db_session.refresh(lora)
    assert lora.is_active is False
    assert f.exists()  # the file is never deleted
    assert all(r["id"] != lora.id for r in (await client.get("/api/loras/")).json()["items"])


@pytest.mark.asyncio
async def test_delete_is_refused_while_a_character_or_shot_references_it(client, db_session, tmp_path):
    admin = await make_user(db_session)
    by_character = await _lora(db_session, admin, "DEB", tmp_path / "DEB.safetensors")
    by_shot = await _lora(db_session, admin, "SHOT", tmp_path / "shot.safetensors")
    await _character_link(db_session, admin, "Deb", by_character)
    await _clip_with_lora(db_session, admin, by_shot.id)
    act_as(admin)
    for lora, word in ((by_character, "character"), (by_shot, "shot")):
        resp = await client.delete(f"/api/loras/{lora.id}")
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"]["error_code"] == "resource_in_use"
        assert word in resp.json()["detail"]["message"]
        await db_session.refresh(lora)
        assert lora.is_active is True


@pytest.mark.asyncio
async def test_duplicates_are_grouped_by_same_file_and_suggested_keep(client, db_session, tmp_path):
    admin = await make_user(db_session)
    same = tmp_path / "SID.safetensors"
    same.write_bytes(b"sid")
    other = tmp_path / "SID2.safetensors"
    other.write_bytes(b"different sid training")
    old = await _lora(db_session, admin, "SID", same)
    new = await _lora(db_session, admin, "SID", same)
    await _lora(db_session, admin, "SID2", other)
    act_as(admin)
    groups = (await client.get("/api/loras/duplicates")).json()["groups"]
    mine = [g for g in groups if {r["id"] for r in g["rows"]} & {old.id, new.id}]
    assert len(mine) == 1 and {r["id"] for r in mine[0]["rows"]} == {old.id, new.id}
    assert mine[0]["suggested_keep_id"] in (old.id, new.id)


@pytest.mark.asyncio
async def test_merge_repoints_links_and_shots_and_removes_the_duplicate(client, db_session, tmp_path):
    admin = await make_user(db_session)
    f = tmp_path / "DEB.safetensors"
    f.write_bytes(b"deb")
    keep = await _lora(db_session, admin, "DEB", f, description="Older description.")
    dup = await _lora(db_session, admin, "DEB", f, description="Newer description.")
    # the duplicate is newer, so its description is the one the kept row ends up with
    from datetime import timedelta
    dup.added_at = keep.added_at + timedelta(days=1)
    await db_session.commit()
    char_a, _ = await _character_link(db_session, admin, "Deb", keep)
    char_b = Character(owner_id=admin.id, name="Deb project", description="Deb")
    db_session.add(char_b)
    await db_session.flush()
    db_session.add(CharacterLoRA(character_id=char_b.id, lora_id=dup.id, trigger="DEB", is_keeper=True,
                                 base_model="FLUX.1 Dev"))
    await db_session.commit()
    clip = await _clip_with_lora(db_session, admin, dup.id)
    act_as(admin)

    resp = await client.post("/api/loras/merge", json={"keep_id": keep.id, "merge_ids": [dup.id]})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["keep_id"] == keep.id and [m["id"] for m in body["merged"]] == [dup.id]
    assert body["repointed"]["character_loras"] == 1 and body["repointed"]["video_clips.lora_stack"] == 1

    db_session.expire_all()
    await db_session.refresh(keep)
    await db_session.refresh(dup)
    await db_session.refresh(clip)
    assert dup.is_active is False and keep.is_active is True
    assert keep.description == "Newer description."
    assert clip.lora_stack[0]["lora_id"] == keep.id
    links = (await db_session.execute(select(CharacterLoRA).where(
        CharacterLoRA.lora_id.in_([keep.id, dup.id])))).scalars().all()
    assert {l.lora_id for l in links} == {keep.id} and len(links) == 2
    assert f.exists()


@pytest.mark.asyncio
async def test_merge_collapses_two_links_of_one_character(client, db_session, tmp_path):
    admin = await make_user(db_session)
    f = tmp_path / "K.safetensors"
    f.write_bytes(b"k")
    keep = await _lora(db_session, admin, "K", f)
    dup = await _lora(db_session, admin, "K", f)
    character, _ = await _character_link(db_session, admin, "Kay", keep, keeper=False)
    db_session.add(CharacterLoRA(character_id=character.id, lora_id=dup.id, trigger="K", is_keeper=True,
                                 base_model="FLUX.1 Dev"))
    await db_session.commit()
    act_as(admin)
    resp = await client.post("/api/loras/merge", json={"keep_id": keep.id, "merge_ids": [dup.id]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["repointed"]["character_links_collapsed"] == 1
    links = (await db_session.execute(select(CharacterLoRA).where(
        CharacterLoRA.character_id == character.id))).scalars().all()
    assert len(links) == 1 and links[0].lora_id == keep.id and links[0].is_keeper is True


@pytest.mark.asyncio
async def test_merge_refuses_rows_that_are_not_the_same_file(client, db_session, tmp_path):
    admin = await make_user(db_session)
    a, b = tmp_path / "NICK.safetensors", tmp_path / "NICK2.safetensors"
    a.write_bytes(b"nick one")
    b.write_bytes(b"nick two, another training")
    nick = await _lora(db_session, admin, "NICK", a)
    nick2 = await _lora(db_session, admin, "NICK2", b)
    missing = await _lora(db_session, admin, "SIERRA2", tmp_path / "gone.safetensors")
    act_as(admin)
    resp = await client.post("/api/loras/merge", json={"keep_id": nick.id, "merge_ids": [nick2.id]})
    assert resp.status_code == 409 and resp.json()["detail"]["error_code"] == "lora_not_duplicate"
    resp = await client.post("/api/loras/merge", json={"keep_id": nick.id, "merge_ids": [missing.id]})
    assert resp.status_code == 409
    for row in (nick, nick2, missing):
        await db_session.refresh(row)
        assert row.is_active is True


@pytest.mark.asyncio
async def test_same_content_in_two_places_counts_as_duplicate(client, db_session, tmp_path):
    admin = await make_user(db_session)
    a, b = tmp_path / "a" / "X.safetensors", tmp_path / "b" / "X.safetensors"
    a.parent.mkdir()
    b.parent.mkdir()
    a.write_bytes(b"identical bytes")
    b.write_bytes(b"identical bytes")
    first = await _lora(db_session, admin, "X", a)
    second = await _lora(db_session, admin, "X", b)
    act_as(admin)
    resp = await client.post("/api/loras/merge", json={"keep_id": first.id, "merge_ids": [second.id]})
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_unlink_from_character_then_delete(client, db_session, tmp_path):
    admin = await make_user(db_session)
    f = tmp_path / "SIERRA2.safetensors"
    lora = await _lora(db_session, admin, "SIERRA2", f)
    other = await _lora(db_session, admin, "SIERRA", tmp_path / "SIERRA.safetensors")
    character, link = await _character_link(db_session, admin, "Sierra", lora, keeper=False)
    keeper = CharacterLoRA(character_id=character.id, lora_id=other.id, trigger="SIERRA", is_keeper=True,
                           base_model="FLUX.1 Dev")
    db_session.add(keeper)
    await db_session.commit()
    link_id, character_id, lora_id, keeper_id = link.id, character.id, lora.id, keeper.id
    act_as(admin)
    refs = (await client.get(f"/api/loras/{lora_id}/references")).json()
    assert refs["can_delete"] is False
    assert refs["characters"][0]["character_id"] == character_id
    assert (await client.delete(f"/api/characters/{character_id}/loras/{keeper_id}x")).status_code == 404
    assert (await client.delete(f"/api/characters/{character_id}/loras/{link_id}")).status_code == 204
    loras = (await client.get(f"/api/characters/{character_id}")).json()["loras"]
    assert [(entry["id"], entry["is_keeper"]) for entry in loras] == [(keeper_id, True)]  # the keeper is untouched
    assert (await client.get(f"/api/loras/{lora_id}/references")).json()["can_delete"] is True
    assert (await client.delete(f"/api/loras/{lora_id}")).status_code == 204


@pytest.mark.asyncio
async def test_unlink_needs_edit_rights(client, db_session, tmp_path):
    owner = await make_user(db_session)
    viewer = await make_user(db_session, role="user")
    lora = await _lora(db_session, owner, "DEB", tmp_path / "DEB.safetensors")
    character, link = await _character_link(db_session, owner, "Deb", lora)
    character_id, link_id = character.id, link.id
    act_as(viewer)
    assert (await client.delete(f"/api/characters/{character_id}/loras/{link_id}")).status_code == 403
    assert len((await db_session.execute(select(CharacterLoRA).where(CharacterLoRA.id == link_id))).all()) == 1
