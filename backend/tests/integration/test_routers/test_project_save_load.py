"""Project save/load, asset library and incremental re-render (owner request, December 7, 2026).

- Asset lineage: versions per entity, parent (replaced version or inpaint base), inputs, model/seed/prompt, uploads,
  rebuilt lineage for older assets, and reuse of an asset in the flow.
- Bundle round trip: export -> import -> export gives the same tables and files once ids are mapped (lossless).
- Bundle safety: zip-slip, symlinks, size and ratio limits, unknown schema_version, checksum mismatch.
- Stale detection: input hash per shot; prompt, still, characters and keyframe changes make a shot stale; moving it
  on the timeline does not.
- Partial re-render: only stale shots get a GPU job, unchanged clips are reused, the export is re-assembled, and an
  old version can be restored.
"""
import hashlib
import io
import json
import os
import zipfile
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from backend.config import get_settings
from backend.models.asset import Asset
from backend.models.job import Job
from backend.models.keyframe import Keyframe
from backend.models.project import Project
from backend.models.storyboard import Storyboard
from backend.models.timeline import Timeline
from backend.models.video_clip import VideoClip
from backend.pipelines.adapters.gates import refresh_gates
from backend.services import asset_library as lib
from backend.services import incremental_render as inc
from backend.services import project_bundle as bundle
from backend.tests.conftest import seed_h3_pack


def _err(resp) -> str:
    return resp.json()["detail"]["error_code"]


@pytest.fixture
def single_user(monkeypatch):
    monkeypatch.setattr(get_settings(), "MM_SINGLE_USER", True)


async def _project(client, db_session, h3_profile, tmp_path, monkeypatch, *, seed=False, title="NaughtyList"):
    monkeypatch.setattr(get_settings(), "STORAGE_BASE_PATH", str(tmp_path / "storage"))
    resp = await client.post("/api/projects/", json={
        "title": title, "core_video_model": "minimax_h3", "workflow_profile_id": h3_profile.id})
    assert resp.status_code == 201, resp.text
    pid = resp.json()["id"]
    track = await client.post(f"/api/projects/{pid}/tracks/", json={"type": "video", "name": "V1"})
    assert track.status_code == 201, track.text
    if seed:
        from backend.dependencies import get_or_create_local_user

        await seed_h3_pack(db_session, await get_or_create_local_user(db_session), tmp_path, monkeypatch)
        refresh_gates()
    return SimpleNamespace(pid=pid, track_id=track.json()["id"])


def _file(tmp_path, name: str, data: bytes) -> str:
    d = tmp_path / "storage" / "outputs"
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_bytes(data)
    return str(p)


def _png(tmp_path, name: str, color=(200, 30, 30)) -> str:
    from PIL import Image

    d = tmp_path / "storage" / "outputs"
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    Image.new("RGB", (64, 36), color).save(p)
    return str(p)


async def _asset(db_session, pid, path, type_="image", subtype="still", job_id=None, mime=None):
    a = Asset(project_id=pid, type=type_, subtype=subtype, storage_path=path, job_id=job_id,
              mime_type=mime or {"image": "image/png", "video": "video/mp4", "audio": "audio/wav"}[type_],
              file_size_bytes=os.path.getsize(path), width=64, height=36)
    db_session.add(a)
    await db_session.flush()
    return a


async def _keyframe(db_session, pid, still_id, character_ids=(), prompt="Deb and Lance raise a toast"):
    from backend.dependencies import LOCAL_USER_ID

    sb = (await db_session.execute(select(Storyboard).where(Storyboard.project_id == pid))).scalar_one()
    kf = Keyframe(storyboard_id=sb.id, index=0, positive_prompt=prompt, mode="t2i", selected_asset_id=still_id,
                  character_ids=list(character_ids), created_by=LOCAL_USER_ID, params={}, lora_stack=[],
                  candidate_asset_ids=[])
    db_session.add(kf)
    await db_session.flush()
    return kf


async def _character(client, pid, name):
    resp = await client.post("/api/characters/", json={"name": name, "description": name, "project_id": pid})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _shot(client, env, start, end, **extra):
    resp = await client.post(f"/api/projects/{env.pid}/videoclips/", json={
        "track_id": env.track_id, "start_ms": start, "end_ms": end, "frames": 124, **extra})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _render_shot(db_session, tmp_path, pid, clip_id, name, data=b"mp4-bytes"):
    """What the H3 worker does on success: a new output asset, then the input hash and lineage hooks."""
    from backend.dependencies import LOCAL_USER_ID

    clip = await db_session.get(VideoClip, clip_id)
    captured = await db_session.run_sync(lambda s: inc.capture_before_render(s, s.get(VideoClip, clip_id)))
    job = Job(user_id=LOCAL_USER_ID, project_id=pid, type="video_generation", source_entity_type="videoclip",
              source_entity_id=clip_id, status="done", route_trace={"tool_id": "h3.fl2va"})
    db_session.add(job)
    await db_session.flush()
    asset = await _asset(db_session, pid, _file(tmp_path, name, data), "video", "clip", job_id=job.id)
    clip.output_asset_id, clip.render_state = asset.id, "done"
    await db_session.flush()
    files = [(SimpleNamespace(role="output", seed=42), asset)]
    await db_session.run_sync(lambda s: inc.on_shot_rendered(s, s.get(VideoClip, clip_id), s.get(Job, job.id),
                                                             [(f, s.get(Asset, a.id)) for f, a in files], captured))
    await db_session.commit()
    return asset.id, job.id


# --------------------------------------------------------------------------- asset lineage

@pytest.mark.asyncio
async def test_asset_lineage_versions_parents_and_reuse(client, db_session, h3_profile, tmp_path, monkeypatch,
                                                        single_user):
    env = await _project(client, db_session, h3_profile, tmp_path, monkeypatch)
    from backend.dependencies import LOCAL_USER_ID

    # An uploaded file is a version-1 asset with origin "uploaded".
    up = await client.post(f"/api/projects/{env.pid}/assets/", files={"file": ("ref.png", open(
        _png(tmp_path, "ref.png"), "rb").read(), "image/png")})
    assert up.status_code == 201, up.text
    upload = await db_session.get(Asset, up.json()["id"])
    await db_session.refresh(upload)
    assert upload.origin == "uploaded" and upload.version == 1 and upload.entity_type == "upload"

    # A FLUX still for a keyframe, then an inpaint on it: version 2, parent = the base image, inputs recorded.
    still = await _asset(db_session, env.pid, _png(tmp_path, "still.png"))
    kf = await _keyframe(db_session, env.pid, None)
    job = Job(user_id=LOCAL_USER_ID, project_id=env.pid, type="image_generation", source_entity_type="keyframe",
              source_entity_id=kf.id, status="done")
    db_session.add(job)
    await db_session.flush()
    params = {"keyframe_id": kf.id, "positive_prompt": "DEB at the gala", "seed": 1101, "model_key": "flux1_dev",
              "mode": "t2i", "lora_stack": [{"name": "FLUX/FRIENDS/DEB.safetensors", "strength": 1.0}]}
    await db_session.run_sync(lambda s: lib.lineage_for_image_job(s, still.id, job.id, params))
    kf.selected_asset_id = still.id
    mask = await _asset(db_session, env.pid, _png(tmp_path, "mask.png", (0, 0, 0)), subtype="i2i")
    inpainted = await _asset(db_session, env.pid, _png(tmp_path, "inpaint.png", (10, 90, 10)), subtype="inpaint")
    ip = {**params, "mode": "inpaint", "source_asset_id": still.id, "mask_asset_id": mask.id, "seed": 601,
          "positive_prompt": "silver-white shark eyes"}
    await db_session.run_sync(lambda s: lib.lineage_for_image_job(s, inpainted.id, job.id, ip))
    await db_session.commit()
    for a in (still, inpainted):
        await db_session.refresh(a)
    assert still.version == 1 and still.entity_type == "keyframe" and still.entity_id == kf.id
    assert still.lineage["model"] == "flux1_dev" and still.lineage["seed"] == 1101
    assert still.lineage["prompt"] == "DEB at the gala" and still.lineage["job_id"] == job.id
    assert inpainted.version == 2 and inpainted.parent_asset_id == still.id
    assert {"role": "base", "asset_id": still.id} in inpainted.lineage["inputs"]
    assert {"role": "mask", "asset_id": mask.id} in inpainted.lineage["inputs"]
    assert inpainted.lineage["seed"] == 601 and inpainted.lineage["mode"] == "inpaint"

    # An export made before lineage existed gets one rebuilt from its job when the library lists it.
    ex_job = Job(user_id=LOCAL_USER_ID, project_id=env.pid, type="render", source_entity_type="project",
                 source_entity_id=env.pid, status="done")
    db_session.add(ex_job)
    await db_session.flush()
    export = await _asset(db_session, env.pid, _file(tmp_path, "render.mp4", b"export"), "video", "export",
                          job_id=ex_job.id)
    await db_session.commit()

    listed = (await client.get(f"/api/projects/{env.pid}/asset-library")).json()
    by_id = {i["id"]: i for i in listed["items"]}
    assert listed["total"] == 5
    assert by_id[export.id]["entity_type"] == "project" and by_id[export.id]["lineage"]["reconstructed"] is True
    assert by_id[inpainted.id]["version"] == 2 and by_id[still.id]["used_in"] == [
        {"slot": "keyframe_still", "entity_id": kf.id}]
    images = (await client.get(f"/api/projects/{env.pid}/asset-library", params={"type": "image"})).json()
    assert {i["type"] for i in images["items"]} == {"image"}
    found = (await client.get(f"/api/projects/{env.pid}/asset-library", params={"q": "shark"})).json()
    assert [i["id"] for i in found["items"]] == [inpainted.id]
    latest = (await client.get(f"/api/projects/{env.pid}/asset-library",
                               params={"entity_type": "keyframe", "latest_only": True})).json()
    assert [i["id"] for i in latest["items"]] == [inpainted.id]

    chain = (await client.get(f"/api/projects/{env.pid}/asset-library/{inpainted.id}/lineage")).json()
    assert [a["id"] for a in chain["ancestors"]] == [still.id]
    assert [v["version"] for v in chain["versions"]] == [1, 2]

    thumb = await client.get(f"/api/projects/{env.pid}/asset-library/{still.id}/thumbnail")
    assert thumb.status_code == 200 and thumb.headers["content-type"] == "image/jpeg"

    # Reuse: the inpaint becomes the keyframe still and the shot's first frame; type mismatches are refused.
    shot = await _shot(client, env, 0, 5167)
    use = await client.post(f"/api/projects/{env.pid}/asset-library/{inpainted.id}/use",
                            json={"slot": "keyframe_still", "target_id": kf.id})
    assert use.status_code == 200, use.text
    use = await client.post(f"/api/projects/{env.pid}/asset-library/{inpainted.id}/use",
                            json={"slot": "shot_first_frame", "target_id": shot})
    assert use.status_code == 200, use.text
    bad = await client.post(f"/api/projects/{env.pid}/asset-library/{export.id}/use",
                            json={"slot": "shot_first_frame", "target_id": shot})
    assert bad.status_code == 422 and _err(bad) == "asset_type_mismatch"
    got = (await client.get(f"/api/projects/{env.pid}/videoclips/{shot}")).json()
    assert got["first_frame_asset_id"] == inpainted.id
    await db_session.refresh(kf)
    assert kf.selected_asset_id == inpainted.id and inpainted.id in kf.candidate_asset_ids


# --------------------------------------------------------------------------- bundle round trip

async def _rich_project(client, db_session, h3_profile, tmp_path, monkeypatch):
    env = await _project(client, db_session, h3_profile, tmp_path, monkeypatch)
    deb, lance = await _character(client, env.pid, "Deb"), await _character(client, env.pid, "Lance")
    still = await _asset(db_session, env.pid, _png(tmp_path, "s1.png"))
    kf = await _keyframe(db_session, env.pid, still.id, [deb, lance])
    await db_session.commit()
    s1 = await _shot(client, env, 0, 5167, keyframe_id=kf.id)
    s2 = await _shot(client, env, 5167, 10334, character_ids=[lance], positive_prompt="Lance at the helm")
    await _render_shot(db_session, tmp_path, env.pid, s1, "c1.mp4", b"clip-one")
    await _render_shot(db_session, tmp_path, env.pid, s2, "c2.mp4", b"clip-two")
    audio_track = await client.post(f"/api/projects/{env.pid}/tracks/", json={"type": "audio", "name": "VO"})
    vo = await _asset(db_session, env.pid, _file(tmp_path, "vo.wav", b"RIFF-voiceover"), "audio", "tts")
    await db_session.commit()
    ac = await client.post(f"/api/projects/{env.pid}/audioclips/", json={
        "track_id": audio_track.json()["id"], "start_ms": 0, "end_ms": 4000, "subtype": "tts",
        "prompt": "And at the helm... Captain Cordelia Nemo Dakkar."})
    assert ac.status_code == 201, ac.text
    use = await client.post(f"/api/projects/{env.pid}/asset-library/{vo.id}/use",
                            json={"slot": "audio_clip", "target_id": ac.json()["id"]})
    assert use.status_code == 200, use.text
    # Trailer features (PR #29): a callout, the project mix and a TTS VO line with two takes.
    base = f"/api/projects/{env.pid}/trailer"
    ov = await client.post(f"{base}/overlays", json={"text": "HIS EXCELLENCY, THE ENVOY", "start_ms": 500,
                                                     "duration_ms": 2500})
    assert ov.status_code == 201, ov.text
    mix = await client.patch(f"{base}/mix", json={"music_duck_db": 7, "clip_audio_gain_db": -12})
    assert mix.status_code == 200, mix.text
    take1 = await _asset(db_session, env.pid, _file(tmp_path, "take1.wav", b"RIFF-take-1"), "audio", "tts")
    take2 = await _asset(db_session, env.pid, _file(tmp_path, "take2.wav", b"RIFF-take-2"), "audio", "tts")
    from backend.models.audio_clip import AudioClip

    line = AudioClip(track_id=audio_track.json()["id"], start_ms=4000, end_ms=8000, order=2, subtype="tts",
                     render_state="done", output_asset_id=take2.id, params={
                         "script": "And at the helm... Captain Cordelia Nemo Dakkar.", "line_id": "B0-1",
                         "takes": [take1.id, take2.id]})
    db_session.add(line)
    await db_session.commit()
    return env, {"still": still.id, "kf": kf.id, "s1": s1, "s2": s2, "vo": vo.id, "deb": deb, "lance": lance,
                 "overlay": ov.json()["id"], "take1": take1.id, "take2": take2.id, "line": line.id}


def _manifest(zip_bytes: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        return json.loads(zf.read("manifest.json"))


@pytest.mark.asyncio
async def test_bundle_round_trip_is_lossless(client, db_session, h3_profile, tmp_path, monkeypatch, single_user):
    env, ids = await _rich_project(client, db_session, h3_profile, tmp_path, monkeypatch)
    resp = await client.get(f"/api/projects/{env.pid}/bundle")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "application/zip"
    assert "NaughtyList.aimm.zip" in resp.headers["content-disposition"]
    m1 = _manifest(resp.content)
    assert m1["format"] == "aimm-project-bundle" and m1["schema_version"] == 1
    assert len(m1["files"]) == 6 and not m1["missing_files"]
    for name in ("projects", "storyboards", "keyframes", "timelines", "tracks", "video_clips", "audio_clips",
                 "assets", "jobs", "characters", "text_overlays", "project_mix"):
        assert m1["tables"][name], name
    assert all("storage_path" not in a for a in m1["tables"]["assets"])

    # Import through the API (the Load / Import Project path).
    imp = await client.post("/api/projects/import", files={"file": ("p.aimm.zip", resp.content, "application/zip")})
    assert imp.status_code == 201, imp.text
    new_pid = imp.json()["project_id"]
    assert new_pid != env.pid and imp.json()["counts"]["assets"] == 6 and imp.json()["warnings"] == []

    # Import the same bundle once more through the service to get the id map, then export it again.
    zpath = tmp_path / "b.zip"
    zpath.write_bytes(resp.content)
    from backend.dependencies import LOCAL_USER_ID

    result = await db_session.run_sync(lambda s: bundle.import_bundle(s, str(zpath), LOCAL_USER_ID))
    await db_session.commit()
    again = await client.get(f"/api/projects/{result['project_id']}/bundle")
    m2 = _manifest(again.content)
    inverse = {new: old for old, new in result["id_map"].items()}
    def canon(tables):  # rows are sorted by id in a manifest; a bundle path is assets/<asset id><ext>
        out = {}
        for t, rows in tables.items():
            rows = [dict(r) for r in rows]
            for r in rows:
                if str(r.get("bundle_path", "")).startswith("assets/"):
                    assert r["bundle_path"].startswith(f"assets/{r['id']}.")
                    r["bundle_path"] = os.path.splitext(r["bundle_path"])[1]
            out[t] = sorted(rows, key=lambda r: str(r.get("id")))
        return out

    def files(fs, mapping=None):
        return sorted((mapping or {}).get(f["asset_id"], f["asset_id"]) + f["sha256"] + str(f["size"]) for f in fs)

    assert canon(bundle._replace_ids(canon(m2["tables"]), inverse)) == canon(m1["tables"])
    assert files(m2["files"], inverse) == files(m1["files"])

    # The restored project works: files are byte-identical, the shots keep characters and keyframe links, the
    # audio clip keeps its TTS asset, and every shot is still fresh (input hashes survived).
    new_assets = (await db_session.execute(select(Asset).where(Asset.project_id == new_pid))).scalars().all()
    by_sha = {hashlib.sha256(open(a.storage_path, "rb").read()).hexdigest() for a in new_assets}
    assert by_sha == {f["sha256"] for f in m1["files"]}
    assert all(a.storage_path.startswith(str(tmp_path / "storage" / "assets" / new_pid)) for a in new_assets)
    status = (await client.get(f"/api/projects/{new_pid}/shots/status")).json()
    assert [s["state"] for s in status["shots"]] == ["fresh", "fresh"]
    shots = (await client.get(f"/api/projects/{new_pid}/videoclips/")).json()["items"]
    first = next(s for s in shots if s["start_ms"] == 0)
    assert first["keyframe_id"] not in (None, ids["kf"]) and len(first["character_ids"]) == 2
    assert not set(first["character_ids"]) & {ids["deb"], ids["lance"]}
    lib_items = (await client.get(f"/api/projects/{new_pid}/asset-library", params={"type": "audio"})).json()
    assert all(i["used_in"][0]["slot"] == "audio_clip" for i in lib_items["items"] if i["used_in"])

    # Callouts, the mix and VO lines (with their takes) come back pointing at the new project's assets.
    from backend.models.audio_clip import AudioClip
    from backend.models.text_overlay import ProjectMix, TextOverlay

    ovs = (await db_session.execute(select(TextOverlay).where(TextOverlay.project_id == new_pid))).scalars().all()
    assert [o.text for o in ovs] == ["HIS EXCELLENCY, THE ENVOY"] and ovs[0].id != ids["overlay"]
    mix = await db_session.get(ProjectMix, new_pid)
    assert mix is not None and mix.music_duck_db == 7
    new_ids = {a.id for a in new_assets}
    vo_lines = [c for c in (await db_session.execute(select(AudioClip))).scalars().all()
                if (c.params or {}).get("line_id") == "B0-1" and c.output_asset_id in new_ids]
    assert len(vo_lines) == 1
    takes = vo_lines[0].params["takes"]
    assert len(takes) == 2 and set(takes) <= new_ids and vo_lines[0].output_asset_id == takes[1]
    tts = (await client.get(f"/api/projects/{new_pid}/asset-library", params={"subtype": "tts"})).json()["items"]
    line_versions = [i for i in tts if i["entity_id"] == vo_lines[0].id]
    assert len(line_versions) == 2 and line_versions[0]["lineage"]["prompt"].startswith("And at the helm")

    # Save As inside the app makes a full copy under a new title.
    copy = await client.post(f"/api/projects/{env.pid}/save-as", json={"title": "NaughtyList v2"})
    assert copy.status_code == 201, copy.text
    proj = (await client.get(f"/api/projects/{copy.json()['project_id']}")).json()
    assert proj["title"] == "NaughtyList v2"


# --------------------------------------------------------------------------- bundle safety

def _zip(entries: dict, manifest: dict | None = None, symlink: str | None = None, compress=zipfile.ZIP_STORED):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if manifest is not None:
            zf.writestr("manifest.json", json.dumps(manifest))
        for name, data in entries.items():
            zf.writestr(name, data, compress_type=compress)
        if symlink:
            info = zipfile.ZipInfo(symlink)
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "/etc/passwd")
    return buf.getvalue()


def _good_manifest(data=b"abc", path="assets/a1.png"):
    return {"format": "aimm-project-bundle", "schema_version": 1, "project_id": "p1",
            "tables": {"projects": [{"id": "p1", "title": "T"}], "assets": []},
            "files": [{"asset_id": "a1", "path": path, "sha256": hashlib.sha256(data).hexdigest(),
                       "size": len(data)}], "external_refs": {}}


@pytest.mark.asyncio
async def test_bundle_safety(client, db_session, tmp_path, monkeypatch, single_user):
    monkeypatch.setattr(get_settings(), "STORAGE_BASE_PATH", str(tmp_path / "storage"))
    before = (await db_session.execute(select(func.count()).select_from(Project))).scalar()

    async def post(data):
        return await client.post("/api/projects/import", files={"file": ("x.zip", data, "application/zip")})

    good = _good_manifest()
    cases = [
        (_zip({"../evil.txt": b"x"}, good), "bundle_unsafe_path"),
        (_zip({"assets/../../evil.txt": b"x"}, good), "bundle_unsafe_path"),
        (_zip({"/etc/evil": b"x"}, good), "bundle_unsafe_path"),
        (_zip({"assets\\..\\evil": b"x"}, good), "bundle_unsafe_path"),
        (_zip({"assets/sub/deep.png": b"x"}, good), "bundle_unsafe_path"),
        (_zip({}, good, symlink="assets/link.png"), "bundle_unsafe_path"),
        (_zip({"assets/a1.png": b"abc"}), "bundle_invalid"),                                 # no manifest
        (_zip({"assets/a1.png": b"abc"}, {**good, "format": "zip"}), "bundle_invalid"),
        (_zip({"assets/a1.png": b"abc"}, {**good, "files": [{**good["files"][0], "path": "assets/zz.png"}]}),
         "bundle_invalid"),
        (b"not a zip at all", "bundle_invalid"),
    ]
    for data, code in cases:
        resp = await post(data)
        assert resp.status_code == 422, (code, resp.text)
        assert _err(resp) == code, resp.text

    # An unknown schema_version is refused with a clear message.
    resp = await post(_zip({"assets/a1.png": b"abc"}, {**good, "schema_version": 99}))
    assert resp.status_code == 422 and _err(resp) == "unsupported_bundle_schema"
    assert "schema_version 99" in resp.json()["detail"]["message"]

    # Checksum mismatch: the file differs from the manifest.
    bad = _good_manifest(b"abc")
    bad["tables"]["assets"] = [{"id": "a1", "project_id": "p1", "type": "image", "subtype": "still",
                                "mime_type": "image/png", "file_size_bytes": 3, "bundle_path": "assets/a1.png"}]
    resp = await post(_zip({"assets/a1.png": b"xyz"}, bad))
    assert resp.status_code == 422 and _err(resp) == "bundle_checksum_mismatch"

    # Zip bomb: a highly compressible entry is refused by ratio.
    bomb = _zip({"assets/a1.png": b"\0" * (4 * 1024 * 1024)}, _good_manifest(b"\0" * (4 * 1024 * 1024)),
                compress=zipfile.ZIP_DEFLATED)
    resp = await post(bomb)
    assert resp.status_code == 422 and _err(resp) == "bundle_compression_ratio"

    # Size limits: the upload is refused while streaming, and the entry count is capped.
    monkeypatch.setattr(get_settings(), "BUNDLE_MAX_BYTES", 100)
    resp = await post(_zip({"assets/a1.png": b"a" * 500}, good))
    assert resp.status_code == 413 and _err(resp) == "bundle_too_large"
    monkeypatch.setattr(get_settings(), "BUNDLE_MAX_BYTES", 10**9)
    monkeypatch.setattr(get_settings(), "BUNDLE_MAX_ENTRIES", 2)
    resp = await post(_zip({"assets/a1.png": b"abc", "assets/a2.png": b"d"}, good))
    assert resp.status_code == 413 and _err(resp) == "bundle_too_many_files"

    # Nothing was created, and nothing was written outside the storage folder.
    after = (await db_session.execute(select(func.count()).select_from(Project))).scalar()
    assert after == before
    assert not (tmp_path / "evil.txt").exists() and not (tmp_path / "storage" / "evil.txt").exists()
    incoming = tmp_path / "storage" / "bundles" / "incoming"
    assert not incoming.exists() or not any(incoming.iterdir())


# --------------------------------------------------------------------------- stale detection

@pytest.mark.asyncio
async def test_stale_detection_per_shot(client, db_session, h3_profile, tmp_path, monkeypatch, single_user):
    env = await _project(client, db_session, h3_profile, tmp_path, monkeypatch)
    deb, lance = await _character(client, env.pid, "Deb"), await _character(client, env.pid, "Lance")
    still = await _asset(db_session, env.pid, _png(tmp_path, "s.png"))
    kf = await _keyframe(db_session, env.pid, still.id, [deb])
    await db_session.commit()
    s1 = await _shot(client, env, 0, 5167, keyframe_id=kf.id)
    s2 = await _shot(client, env, 5167, 10334, positive_prompt="Lance at the helm")
    s3 = await _shot(client, env, 10334, 15501, positive_prompt="never rendered")
    await _render_shot(db_session, tmp_path, env.pid, s1, "a.mp4")
    await _render_shot(db_session, tmp_path, env.pid, s2, "b.mp4")
    url = f"/api/projects/{env.pid}/shots/status"

    def states(body):
        return {s["clip_id"]: s["state"] for s in body["shots"]}

    body = (await client.get(url)).json()
    assert states(body) == {s1: "fresh", s2: "fresh", s3: "unrendered"}
    assert body["needs_render"] == [s3]

    base = f"/api/projects/{env.pid}/videoclips"
    # Prompt edit -> stale, with the reason; putting it back -> fresh again.
    await client.patch(f"{base}/{s2}", json={"positive_prompt": "Lance at the helm, closed smile"})
    body = (await client.get(url)).json()
    assert states(body)[s2] == "stale"
    assert next(s for s in body["shots"] if s["clip_id"] == s2)["reasons"] == ["positive_prompt"]
    await client.patch(f"{base}/{s2}", json={"positive_prompt": "Lance at the helm"})
    assert states((await client.get(url)).json())[s2] == "fresh"

    # Moving a shot on the timeline (same length) is not a change to what it renders.
    await client.patch(f"{base}/{s2}", json={"start_ms": 6000, "end_ms": 11167})
    assert states((await client.get(url)).json())[s2] == "fresh"
    # Changing its length is.
    await client.patch(f"{base}/{s2}", json={"end_ms": 12000})
    assert states((await client.get(url)).json())[s2] == "stale"
    await client.patch(f"{base}/{s2}", json={"end_ms": 11167})

    # Characters on a shot.
    await client.patch(f"{base}/{s2}", json={"character_ids": [lance]})
    body = (await client.get(url)).json()
    assert states(body)[s2] == "stale"
    assert "character_ids" in next(s for s in body["shots"] if s["clip_id"] == s2)["reasons"]

    # An inpaint on the linked keyframe (a new selected still) makes its shot stale.
    inpainted = await _asset(db_session, env.pid, _png(tmp_path, "ip.png", (1, 2, 3)), subtype="inpaint")
    await db_session.commit()
    await client.post(f"/api/projects/{env.pid}/asset-library/{inpainted.id}/use",
                      json={"slot": "keyframe_still", "target_id": kf.id})
    body = (await client.get(url)).json()
    assert states(body)[s1] == "stale"
    assert next(s for s in body["shots"] if s["clip_id"] == s1)["reasons"] == ["keyframe_still"]

    # A different keeper LoRA on a named character changes the hash too.
    clip = await db_session.get(VideoClip, s1)
    before = await db_session.run_sync(lambda s: inc.input_hash(inc.shot_inputs(s, s.get(VideoClip, s1))))
    from backend.models.character import Character

    ch = await db_session.get(Character, deb)
    ch.portrait_asset_id = still.id
    await db_session.flush()
    after = await db_session.run_sync(lambda s: inc.input_hash(inc.shot_inputs(s, s.get(VideoClip, s1))))
    assert before != after and clip is not None
    await db_session.rollback()


# --------------------------------------------------------------------------- partial re-render

@pytest.mark.asyncio
async def test_partial_rerender_reuses_unchanged_clips(client, db_session, h3_profile, tmp_path, monkeypatch,
                                                       single_user, dispatched):
    env = await _project(client, db_session, h3_profile, tmp_path, monkeypatch, seed=True)
    shots = [await _shot(client, env, i * 5167, (i + 1) * 5167, positive_prompt=f"beat {i}") for i in range(3)]
    old = {}
    for i, sid in enumerate(shots):
        old[sid], _ = await _render_shot(db_session, tmp_path, env.pid, sid, f"v1_{i}.mp4", f"v1-{i}".encode())
    status = (await client.get(f"/api/projects/{env.pid}/shots/status")).json()
    assert [s["state"] for s in status["shots"]] == ["fresh"] * 3

    changed = shots[1]
    await client.patch(f"/api/projects/{env.pid}/videoclips/{changed}", json={"positive_prompt": "beat 1, gills"})

    dry = (await client.post(f"/api/projects/{env.pid}/rerender", json={"dry_run": True})).json()
    assert dry["status"] == "dry_run" and [r["clip_id"] for r in dry["rerender"]] == [changed]
    assert [r["clip_id"] for r in dry["reuse"]] == [shots[0], shots[2]]
    assert not dispatched

    resp = await client.post(f"/api/projects/{env.pid}/rerender", json={"resolution": "1920x1080"})
    assert resp.status_code == 202, resp.text
    plan = resp.json()
    assert plan["status"] == "rendering_shots" and list(plan["shot_jobs"]) == [changed]
    gpu = [c for c in dispatched if c["task"] == "h3.run_core_operation"]
    assert len(gpu) == 1 and gpu[0]["args"][3]["clip_id"] == changed
    assert [c["task"] for c in dispatched if c["task"] == "rerender.finalize"] == ["rerender.finalize"]

    # While the shot job runs the plan waits; nothing is assembled.
    waiting = (await client.get(f"/api/projects/{env.pid}/rerender")).json()
    assert waiting["status"] == "rendering_shots"
    assert not [c for c in dispatched if c["task"] == "finishing.render_timeline"]

    # The worker finishes the changed shot (new version), then the plan queues the re-assembly.
    job_id = plan["shot_jobs"][changed]
    new_asset, _ = await _render_shot(db_session, tmp_path, env.pid, changed, "v2_1.mp4", b"v2-1")
    job = await db_session.get(Job, job_id)
    job.status = "done"
    await db_session.commit()
    done = (await client.get(f"/api/projects/{env.pid}/rerender")).json()
    assert done["status"] == "assembling" and done["render_job_id"]
    assembly = [c for c in dispatched if c["task"] == "finishing.render_timeline"]
    assert len(assembly) == 1 and assembly[0]["args"][1]["resolution"] == "1920x1080"

    # The re-assembly uses the old clips for unchanged shots and the new one for the changed shot.
    from backend.tasks.finishing_tasks import build_render_plan

    clips, _audio, _notes = await db_session.run_sync(lambda s: build_render_plan(s, env.pid))
    paths = [os.path.basename(c.path) for c in clips]
    assert paths == ["v1_0.mp4", "v2_1.mp4", "v1_2.mp4"]
    status = (await client.get(f"/api/projects/{env.pid}/shots/status")).json()
    assert [s["state"] for s in status["shots"]] == ["fresh"] * 3

    # Nothing stale: a re-render only re-assembles.
    dispatched.clear()
    again = (await client.post(f"/api/projects/{env.pid}/rerender", json={})).json()
    assert again["status"] == "assembling" and again["rerender"] == []
    assert [c["task"] for c in dispatched] == ["finishing.render_timeline"]

    # The old version is kept: revert the shot to v1 (its prompt comes back too) and it is fresh.
    versions = (await client.get(f"/api/projects/{env.pid}/asset-library/{new_asset}/lineage")).json()["versions"]
    assert [v["id"] for v in versions] == [old[changed], new_asset]
    assert versions[1]["parent_asset_id"] == old[changed]
    rev = await client.post(f"/api/projects/{env.pid}/asset-library/{old[changed]}/use",
                            json={"slot": "shot_output", "target_id": changed})
    assert rev.status_code == 200, rev.text
    clip = (await client.get(f"/api/projects/{env.pid}/videoclips/{changed}")).json()
    assert clip["output_asset_id"] == old[changed] and clip["positive_prompt"] == "beat 1"
    status = (await client.get(f"/api/projects/{env.pid}/shots/status")).json()
    assert [s["state"] for s in status["shots"]] == ["fresh"] * 3
