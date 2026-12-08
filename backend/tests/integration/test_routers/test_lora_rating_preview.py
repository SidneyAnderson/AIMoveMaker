"""LoRA content rating, NSFW derivation and override, preview image endpoints, Civitai backfill (Dec 8, 2026)."""
import io
import os
import sqlite3
import subprocess
import sys
import uuid
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import select

from backend.config import get_settings
from backend.models.lora_registry import LoRARegistry
from backend.tests.conftest import act_as, make_user

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
REPO = Path(__file__).resolve().parents[4]


@pytest.fixture(autouse=True)
def previews_in_tmp(monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "STORAGE_BASE_PATH", str(tmp_path / "storage"))


async def _admin(db_session):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    return admin


async def _make(client, name="l", **extra):
    resp = await client.post("/api/loras/", json={"name": name, "display_name": name, "architecture": "minimax_h3",
                                                  "storage_path": f"/l/{name}", "core_video_model": "minimax_h3",
                                                  **extra})
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_a_new_lora_is_sfw_pg_with_no_preview(client, db_session):
    await _admin(db_session)
    lora = await _make(client, "plain-" + uuid.uuid4().hex[:6])
    assert (lora["content_rating"], lora["nsfw_flag"], lora["rating_source"], lora["has_preview"]) == (
        "PG", False, "default", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("rating,nsfw", [("PG", False), ("PG-13", False), ("R", True), ("X", True), ("XXX", True),
                                         ("Adult", True)])
async def test_nsfw_is_derived_from_the_rating(client, db_session, rating, nsfw):
    await _admin(db_session)
    lora = await _make(client, "r-" + uuid.uuid4().hex[:6], content_rating=rating)
    assert lora["nsfw_flag"] is nsfw and lora["rating_source"] == "user"
    assert lora["content_rating"] == ("X" if rating == "Adult" else rating)


@pytest.mark.asyncio
async def test_user_can_override_rating_and_flag(client, db_session):
    await _admin(db_session)
    lora = await _make(client, "ov-" + uuid.uuid4().hex[:6])
    r = (await client.patch(f"/api/loras/{lora['id']}", json={"content_rating": "XXX"})).json()
    assert (r["content_rating"], r["nsfw_flag"], r["rating_source"]) == ("XXX", True, "user")
    r = (await client.patch(f"/api/loras/{lora['id']}", json={"content_rating": "PG-13"})).json()
    assert (r["content_rating"], r["nsfw_flag"]) == ("PG-13", False)
    # flag alone moves the rating the least amount needed, so rating and flag never disagree
    r = (await client.patch(f"/api/loras/{lora['id']}", json={"nsfw_flag": True})).json()
    assert (r["content_rating"], r["nsfw_flag"]) == ("R", True)
    r = (await client.patch(f"/api/loras/{lora['id']}", json={"nsfw_flag": False})).json()
    assert (r["content_rating"], r["nsfw_flag"]) == ("PG-13", False)
    bad = await client.patch(f"/api/loras/{lora['id']}", json={"content_rating": "banana"})
    assert bad.status_code == 422


@pytest.mark.asyncio
async def test_list_has_nsfw_filter_and_tab_counts(client, db_session):
    await _admin(db_session)
    tag = uuid.uuid4().hex[:6]
    safe = await _make(client, f"s-{tag}")
    spicy = await _make(client, f"n-{tag}", content_rating="X")
    everything = (await client.get("/api/loras/")).json()
    sfw_tab = (await client.get("/api/loras/", params={"nsfw": "false"})).json()
    nsfw_tab = (await client.get("/api/loras/", params={"nsfw": "true"})).json()
    assert safe["id"] in {i["id"] for i in sfw_tab["items"]} and spicy["id"] not in {i["id"] for i in sfw_tab["items"]}
    assert spicy["id"] in {i["id"] for i in nsfw_tab["items"]}
    # both tabs report the same two numbers whichever tab is open
    assert (sfw_tab["sfw_count"], sfw_tab["nsfw_count"]) == (nsfw_tab["sfw_count"], nsfw_tab["nsfw_count"])
    assert sfw_tab["sfw_count"] == sfw_tab["total"] and nsfw_tab["nsfw_count"] == nsfw_tab["total"]
    assert everything["total"] == everything["sfw_count"] + everything["nsfw_count"]


@pytest.mark.asyncio
async def test_preview_upload_serve_replace_delete(client, db_session):
    await _admin(db_session)
    lora = await _make(client, "pv-" + uuid.uuid4().hex[:6])
    assert (await client.get(f"/api/loras/{lora['id']}/preview")).status_code == 404
    up = await client.put(f"/api/loras/{lora['id']}/preview", files={"file": ("a.jpg", io.BytesIO(JPEG), "image/jpeg")})
    assert up.status_code == 200 and up.json()["has_preview"] and up.json()["preview_source"] == "upload"
    assert "preview_path" not in up.text and str(get_settings().STORAGE_BASE_PATH) not in up.text
    got = await client.get(f"/api/loras/{lora['id']}/preview")
    assert got.status_code == 200 and got.content == JPEG and got.headers["content-type"] == "image/jpeg"
    old = next(Path(get_settings().STORAGE_BASE_PATH, "lora_previews").glob(f"{lora['id']}.*"))
    await client.put(f"/api/loras/{lora['id']}/preview", files={"file": ("b.png", io.BytesIO(PNG), "image/png")})
    got = await client.get(f"/api/loras/{lora['id']}/preview")
    assert got.content == PNG and got.headers["content-type"] == "image/png"
    assert not old.exists() and len(list(old.parent.glob(f"{lora['id']}.*"))) == 1  # the old file is gone
    gone = await client.delete(f"/api/loras/{lora['id']}/preview")
    assert gone.status_code == 200 and gone.json()["has_preview"] is False
    assert (await client.get(f"/api/loras/{lora['id']}/preview")).status_code == 404


@pytest.mark.asyncio
async def test_preview_rejects_non_images_by_content_not_name(client, db_session):
    await _admin(db_session)
    lora = await _make(client, "bad-" + uuid.uuid4().hex[:6])
    resp = await client.put(f"/api/loras/{lora['id']}/preview",
                            files={"file": ("pic.jpg", io.BytesIO(b"#!/bin/sh\necho hi"), "image/jpeg")})
    assert resp.status_code == 422
    big = await client.put(f"/api/loras/{lora['id']}/preview",
                           files={"file": ("pic.jpg", io.BytesIO(JPEG + b"0" * (8 * 1024 * 1024)), "image/jpeg")})
    assert big.status_code == 422


def _version(images, model_nsfw=False, level=7):
    model = {"name": "Retro Fantasy", "type": "LORA"}
    if model_nsfw is not _MISSING:
        model["nsfw"] = model_nsfw
    return {"id": 3388934, "modelId": 2988830, "name": "v1.0", "baseModel": "MiniMax H3", "nsfwLevel": level,
            "trainedWords": ["retr0Fantasy"], "files": [{"id": 1, "name": "x.safetensors", "primary": True}],
            "model": model, "images": images}


_MISSING = object()


def _civ_images():
    base = "https://image.civitai.com/key/{u}/original=true/{n}.mp4"
    spec = [(2, "a", 11), (2, "b", 12), (1, "c", 13), (4, "d", 14), (2, "e", 15), (1, "f", 16)]
    return [{"url": base.format(u=u, n=n), "nsfwLevel": lv, "type": "video", "width": 1376, "height": 768}
            for lv, u, n in spec]


async def _civitai_lora(db_session, **fields):
    admin = await make_user(db_session)
    lora = LoRARegistry(name="cv-" + uuid.uuid4().hex[:6], display_name="Retro", architecture="minimax_h3",
                        storage_path="/l/cv", added_by=admin.id, civitai_id="2988830", core_video_model="minimax_h3",
                        **fields)
    db_session.add(lora)
    await db_session.commit()
    act_as(admin)
    return lora


@pytest.mark.asyncio
@respx.mock
async def test_refresh_from_civitai_sets_rating_and_downloads_a_matching_preview(client, db_session, monkeypatch):
    monkeypatch.setenv("CIVITAI_API_KEY", "test-key-not-real")
    lora = await _civitai_lora(db_session, civitai_version_id="3388934")
    respx.get("https://civitai.com/api/v1/model-versions/3388934").mock(
        return_value=httpx.Response(200, json=_version(_civ_images())))
    thumb = respx.get(url__regex=r"https://image\.civitai\.com/key/\w/anim=false,transcode=true,width=450/\d+\.jpeg"
                      ).mock(return_value=httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"}))
    resp = await client.post(f"/api/loras/{lora.id}/refresh-civitai")
    body = resp.json()
    assert resp.status_code == 200 and body["status"] == "ok" and body["preview"] == "downloaded"
    assert (body["lora"]["content_rating"], body["lora"]["nsfw_flag"], body["lora"]["rating_source"]) == (
        "PG-13", False, "civitai_card")  # the card says not NSFW; its level 7 includes PG-13
    assert body["lora"]["has_preview"] and body["lora"]["preview_source"] == "civitai"
    assert (await client.get(f"/api/loras/{lora.id}/preview")).content == JPEG
    assert "test-key-not-real" not in resp.text and "test-key-not-real" not in str(thumb.calls[0].request.headers)
    # the picked example is a PG-13 one (never the R one)
    assert "/14.jpeg" not in str(thumb.calls[0].request.url)


@pytest.mark.asyncio
@respx.mock
async def test_flagged_civitai_lora_is_nsfw_and_previews_at_its_level(client, db_session):
    lora = await _civitai_lora(db_session, civitai_version_id="3388934")
    respx.get("https://civitai.com/api/v1/model-versions/3388934").mock(
        return_value=httpx.Response(200, json=_version(_civ_images(), model_nsfw=True)))
    thumb = respx.get(url__regex=r"https://image\.civitai\.com/.*").mock(
        return_value=httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"}))
    body = (await client.post(f"/api/loras/{lora.id}/refresh-civitai")).json()
    assert (body["lora"]["content_rating"], body["lora"]["nsfw_flag"]) == ("R", True)
    assert "/14.jpeg" in str(thumb.calls[0].request.url)  # the R example


@pytest.mark.asyncio
@respx.mock
async def test_user_rating_and_uploaded_preview_survive_a_refresh(client, db_session):
    lora = await _civitai_lora(db_session, civitai_version_id="3388934")
    await client.patch(f"/api/loras/{lora.id}", json={"content_rating": "X"})
    await client.put(f"/api/loras/{lora.id}/preview", files={"file": ("a.png", io.BytesIO(PNG), "image/png")})
    respx.get("https://civitai.com/api/v1/model-versions/3388934").mock(
        return_value=httpx.Response(200, json=_version(_civ_images())))
    body = (await client.post(f"/api/loras/{lora.id}/refresh-civitai", params={"force_preview": "true"})).json()
    assert (body["lora"]["content_rating"], body["lora"]["rating_source"], body["lora"]["preview_source"]) == (
        "X", "user", "upload")
    assert (await client.get(f"/api/loras/{lora.id}/preview")).content == PNG


@pytest.mark.asyncio
@respx.mock
async def test_backfill_is_idempotent_and_skips_character_loras(client, db_session):
    tag = uuid.uuid4().hex[:6]
    cv = await _civitai_lora(db_session, civitai_version_id="3388934")
    local = await _make(client, f"nick-{tag}")  # no Civitai id: a user-trained character LoRA
    route = respx.get("https://civitai.com/api/v1/model-versions/3388934").mock(
        return_value=httpx.Response(200, json=_version(_civ_images())))
    thumb = respx.get(url__regex=r"https://image\.civitai\.com/.*").mock(
        return_value=httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"}))
    first = (await client.post("/api/loras/refresh-civitai")).json()["results"]
    mine = [r for r in first if r["id"] == cv.id]
    assert mine and mine[0]["status"] == "ok" and local["id"] not in {r["id"] for r in first}
    calls_after_first = (route.call_count, thumb.call_count)
    second = (await client.post("/api/loras/refresh-civitai")).json()["results"]
    assert [r["status"] for r in second if r["id"] == cv.id] == ["skipped"]
    assert (route.call_count, thumb.call_count) == calls_after_first  # nothing re-fetched
    kept = (await client.get(f"/api/loras/{local['id']}")).json()
    assert (kept["content_rating"], kept["nsfw_flag"], kept["has_preview"]) == ("PG", False, False)


@pytest.mark.asyncio
@respx.mock
async def test_refresh_failure_leaves_the_lora_unchanged(client, db_session):
    lora = await _civitai_lora(db_session, civitai_version_id="3388934")
    respx.get("https://civitai.com/api/v1/model-versions/3388934").mock(return_value=httpx.Response(500))
    body = (await client.post(f"/api/loras/{lora.id}/refresh-civitai")).json()
    assert body["status"] == "failed"
    # Civitai could not be read and nothing was decided before: unrated, shown as NSFW until the user chooses.
    assert (body["lora"]["content_rating"], body["lora"]["rating_source"], body["lora"]["nsfw_flag"],
            body["lora"]["has_preview"]) == ("PG", "unknown", True, False)


@pytest.mark.asyncio
@respx.mock
async def test_import_registration_rates_and_previews_a_civitai_lora(db_session):
    """The importer's registration step (sync) uses the same rules."""
    from backend.importer.pipeline import _rate_and_preview

    admin = await make_user(db_session)
    lora = LoRARegistry(id=str(uuid.uuid4()), name="imp-" + uuid.uuid4().hex[:6], display_name="I",
                        architecture="minimax_h3", storage_path="/l/i", added_by=admin.id, civitai_id="1")
    meta = {"version_id": "9", "model_nsfw": True, "nsfw_level": 8, "images": [
        {"url": "https://image.civitai.com/k/x/original=true/5.jpeg", "nsfwLevel": 8, "type": "image"}]}
    respx.get(url__regex=r"https://image\.civitai\.com/.*").mock(
        return_value=httpx.Response(200, content=PNG, headers={"content-type": "image/png"}))
    _rate_and_preview(lora, meta)
    assert (lora.content_rating, lora.nsfw_flag, lora.rating_source, lora.civitai_version_id) == (
        "X", True, "civitai_card", "9")
    assert lora.preview_path and Path(lora.preview_path).read_bytes() == PNG
    broken = LoRARegistry(id=str(uuid.uuid4()), name="b", display_name="b", architecture="x", storage_path="/x",
                          added_by=admin.id)
    _rate_and_preview(broken, {"images": None, "nsfw_level": 1})  # no usable data: no crash, stays default
    assert broken.preview_path is None


VERSION_URL = "https://civitai.com/api/v1/model-versions/3388934"
THUMB = r"https://image\.civitai\.com/.*"


def _jpeg():
    return httpx.Response(200, content=JPEG, headers={"content-type": "image/jpeg"})


async def _import_row(db_session, lora, source_url):
    from backend.models.job import Job
    from backend.models.model_import import ModelImport

    job = Job(project_id=None, user_id=lora.added_by, type="model_import", source_entity_type="library",
              source_entity_id="import", celery_queue="import_cpu", priority="normal")
    db_session.add(job)
    await db_session.flush()
    imp = ModelImport(job_id=job.id, imported_by=lora.added_by, source="civitai" if source_url else "local",
                      source_url=source_url, lora_id=lora.id, status="registered")
    db_session.add(imp)
    await db_session.commit()
    return imp


@pytest.mark.asyncio
@respx.mock
async def test_card_nsfw_rates_from_the_card(client, db_session):
    lora = await _civitai_lora(db_session, civitai_version_id="3388934")
    respx.get(VERSION_URL).mock(return_value=httpx.Response(200, json=_version(_civ_images(), model_nsfw=True, level=28)))
    respx.get(url__regex=THUMB).mock(return_value=_jpeg())
    body = (await client.post(f"/api/loras/{lora.id}/refresh-civitai")).json()
    assert (body["lora"]["content_rating"], body["lora"]["nsfw_flag"], body["lora"]["rating_source"]) == (
        "XXX", True, "civitai_card")


@pytest.mark.asyncio
@respx.mock
async def test_card_sfw_rates_from_the_card_and_rerates_the_legacy_rule(client, db_session):
    """A LoRA rated by the old example-image rule ("civitai") is re-rated by the card on refresh."""
    lora = await _civitai_lora(db_session, civitai_version_id="3388934", content_rating="X", nsfw_flag=True,
                               rating_source="civitai")
    respx.get(VERSION_URL).mock(return_value=httpx.Response(200, json=_version(_civ_images(), model_nsfw=False)))
    respx.get(url__regex=THUMB).mock(return_value=_jpeg())
    body = (await client.post(f"/api/loras/{lora.id}/refresh-civitai")).json()
    assert (body["lora"]["content_rating"], body["lora"]["nsfw_flag"], body["lora"]["rating_source"]) == (
        "PG-13", False, "civitai_card")


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize("domain,rating,nsfw", [("civitai.red", "R", True), ("civitai.com", "PG", False)])
async def test_no_card_signal_uses_the_source_domain(client, db_session, domain, rating, nsfw):
    lora = await _civitai_lora(db_session, civitai_version_id="3388934")
    await _import_row(db_session, lora, f"https://{domain}/models/2988830?modelVersionId=3388934")
    respx.get(VERSION_URL).mock(return_value=httpx.Response(200, json=_version(_civ_images(), model_nsfw=_MISSING)))
    respx.get(url__regex=THUMB).mock(return_value=_jpeg())
    body = (await client.post(f"/api/loras/{lora.id}/refresh-civitai")).json()
    assert (body["lora"]["content_rating"], body["lora"]["nsfw_flag"], body["lora"]["rating_source"]) == (
        rating, nsfw, "civitai_domain")
    assert body["lora"]["source_url"].startswith(f"https://{domain}/")  # the source URL is recorded on the LoRA


@pytest.mark.asyncio
@respx.mock
async def test_no_card_signal_and_no_domain_is_unrated_until_the_user_chooses(client, db_session):
    lora = await _civitai_lora(db_session, civitai_version_id="3388934")
    respx.get(VERSION_URL).mock(return_value=httpx.Response(200, json=_version(_civ_images(), model_nsfw=_MISSING)))
    respx.get(url__regex=THUMB).mock(return_value=_jpeg())
    body = (await client.post(f"/api/loras/{lora.id}/refresh-civitai")).json()
    assert (body["lora"]["rating_source"], body["lora"]["nsfw_flag"]) == ("unknown", True)  # shown as NSFW
    nsfw_tab = (await client.get("/api/loras/", params={"nsfw": "true"})).json()
    assert lora.id in {x["id"] for x in nsfw_tab["items"]}
    # the user picks SFW on the card: a sticky override
    chosen = (await client.patch(f"/api/loras/{lora.id}", json={"nsfw_flag": False})).json()
    assert (chosen["content_rating"], chosen["nsfw_flag"], chosen["rating_source"]) == ("PG", False, "user")
    again = (await client.post(f"/api/loras/{lora.id}/refresh-civitai")).json()
    assert (again["lora"]["nsfw_flag"], again["lora"]["rating_source"]) == (False, "user")


@pytest.mark.asyncio
async def test_local_import_without_civitai_data_is_unrated(db_session):
    from backend.importer.pipeline import _rate_and_preview

    admin = await make_user(db_session)
    lora = LoRARegistry(id=str(uuid.uuid4()), name="loc", display_name="Local", architecture="minimax_h3",
                        storage_path="/l/loc", added_by=admin.id)
    _rate_and_preview(lora, {}, None)
    assert (lora.rating_source, lora.nsfw_flag) == ("unknown", True)
    red = LoRARegistry(id=str(uuid.uuid4()), name="red", display_name="Red", architecture="minimax_h3",
                       storage_path="/l/red", added_by=admin.id)
    _rate_and_preview(red, {}, "https://civitai.red/api/download/models/1")
    assert (red.content_rating, red.nsfw_flag, red.rating_source) == ("R", True, "civitai_domain")


@pytest.mark.asyncio
@respx.mock
async def test_user_override_is_sticky_against_card_and_domain(client, db_session):
    lora = await _civitai_lora(db_session, civitai_version_id="3388934",
                               source_url="https://civitai.red/models/2988830")
    await client.patch(f"/api/loras/{lora.id}", json={"nsfw_flag": False})
    respx.get(VERSION_URL).mock(return_value=httpx.Response(200, json=_version(_civ_images(), model_nsfw=True)))
    respx.get(url__regex=THUMB).mock(return_value=_jpeg())
    body = (await client.post(f"/api/loras/{lora.id}/refresh-civitai")).json()
    assert (body["lora"]["nsfw_flag"], body["lora"]["rating_source"]) == (False, "user")
    await client.post("/api/loras/refresh-civitai", params={"force": "true"})
    kept = (await client.get(f"/api/loras/{lora.id}")).json()
    assert (kept["nsfw_flag"], kept["rating_source"]) == (False, "user")


@pytest.mark.asyncio
@respx.mock
async def test_civitai_failure_keeps_a_decided_rating(client, db_session):
    lora = await _civitai_lora(db_session, civitai_version_id="3388934", content_rating="PG-13",
                               rating_source="civitai_card")
    respx.get(VERSION_URL).mock(return_value=httpx.Response(503))
    body = (await client.post(f"/api/loras/{lora.id}/refresh-civitai")).json()
    assert body["status"] == "failed"
    assert (body["lora"]["content_rating"], body["lora"]["rating_source"], body["lora"]["nsfw_flag"]) == (
        "PG-13", "civitai_card", False)


@pytest.mark.asyncio
async def test_import_view_carries_the_lora_rating_for_the_end_of_import_prompt(client, db_session):
    lora = await _civitai_lora(db_session, rating_source="unknown", nsfw_flag=True)
    imp = await _import_row(db_session, lora, None)
    view = (await client.get(f"/api/models/imports/{imp.id}")).json()
    assert view["lora"]["id"] == lora.id and view["lora"]["rating_source"] == "unknown"
    listed = (await client.get("/api/models/imports")).json()
    assert [v["lora"]["rating_source"] for v in listed if v["id"] == imp.id] == ["unknown"]


def test_migration_rates_flagged_rows_r_and_is_idempotent(tmp_path):
    db = tmp_path / "m.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{db.as_posix()}", "SECRET_KEY": "t", "ENVIRONMENT": "test"}

    def alembic(*args):
        r = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=REPO, env=env, capture_output=True,
                           text=True, timeout=180)
        assert r.returncode == 0, r.stderr or r.stdout

    alembic("upgrade", "a7c3e9d1b4f2")
    uid = str(uuid.uuid4())
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO users (id,email,full_name,password_hash,global_role,is_active,auto_save_interval_s,"
                     "approval_state,force_password_change,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (uid, "a@x", "A", "h", "admin", 1, 300, "approved", 0, "2026-01-01"))
        for lid, flag in (("flagged", 1), ("plain", 0)):
            conn.execute(
                "INSERT INTO lora_registry (id,name,display_name,architecture,storage_path,trigger_words,nsfw_flag,"
                "weight_default,added_by,added_at,is_active,visibility,target_partition,default_slot,key_layout,"
                "converted,original_disposition) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (lid, lid, lid, "minimax_h3", "/x", "[]", flag, 1.0, uid, "2026-01-01", 1, "global", "n_a", "general",
                 "unknown", 0, "not_applicable"))
    alembic("upgrade", "head")
    with sqlite3.connect(db) as conn:
        rows = dict((r[0], r[1:]) for r in conn.execute("SELECT id, content_rating, rating_source FROM lora_registry"))
    assert rows["flagged"] == ("R", "user") and rows["plain"] == ("PG", "default")
