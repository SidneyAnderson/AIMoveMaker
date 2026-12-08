"""Model and LoRA descriptions: column and migration, PATCH, import population, idempotent seeding, backfill."""
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

from backend import descriptions as d
from backend.audio_registry import AUDIO_TOOL_PACK, seed_audio_registry
from backend.config import get_settings
from backend.h3_registry import COMPANION_SPECS, _generator_specs
from backend.image_registry import IMAGE_MODEL_PACK, seed_image_registry
from backend.importer import pipeline
from backend.models.character import Character, CharacterLoRA
from backend.models.lora_registry import LoRARegistry
from backend.models.model_import import ModelImport
from backend.models.model_registry import ModelRegistry
from backend.tests.conftest import act_as, make_user, seed_h3_pack
from backend.tests.integration.test_routers.test_model_import import (
    _engineer, _sync, fake_runtime, h3_lora, lib,  # noqa: F401 (lib is a fixture)
)

REPO = Path(__file__).resolve().parents[4]
HEAD = "b8d4f1a6c2e9"


def _alembic(db: Path, *args: str):
    env = os.environ.copy()
    env.update({"DATABASE_URL": f"sqlite+aiosqlite:///{db.as_posix()}", "SECRET_KEY": "test-secret",
                "ENVIRONMENT": "test"})
    out = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=REPO, env=env, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stderr or out.stdout


def _cols(db: Path, table: str) -> dict:
    with sqlite3.connect(db) as conn:
        return {r[1]: r for r in conn.execute(f"PRAGMA table_info({table})")}


# --- migration -------------------------------------------------------------------------------------------------

def test_migration_adds_nullable_description_and_reverses(tmp_path):
    db = tmp_path / "desc.db"
    _alembic(db, "upgrade", "a7c3e9d1b4f2")
    assert "description" not in _cols(db, "model_registry") and "description" not in _cols(db, "lora_registry")
    _alembic(db, "upgrade", HEAD)  # this migration's own revision, so later migrations cannot break the test
    for table in ("model_registry", "lora_registry"):
        col = _cols(db, table)["description"]
        assert col[2].upper() == "TEXT" and col[3] == 0  # nullable Text
    with sqlite3.connect(db) as conn:
        assert [r[0] for r in conn.execute("SELECT version_num FROM alembic_version")] == [HEAD]
    _alembic(db, "downgrade", "a7c3e9d1b4f2")
    assert "description" not in _cols(db, "model_registry") and "description" not in _cols(db, "lora_registry")


# --- text helpers ----------------------------------------------------------------------------------------------

def test_strip_html_and_truncate():
    html = ("<p>Painterly <b>retro</b> fantasy&nbsp;art &amp; mist.</p><ul><li>Dragons</li><li>Knights</li></ul>"
            "<script>alert(1)</script><br/>Use weight 0.8")
    assert d.strip_html(html) == "Painterly retro fantasy art & mist. Dragons Knights Use weight 0.8"
    assert d.strip_html(None) == "" and d.strip_html("<<<broken") != ""
    long = "Sentence number one is here. " * 40
    cut = d.truncate(long)
    assert len(cut) <= d.DESCRIPTION_MAX_CHARS and cut.endswith(".")
    assert d.truncate("x" * 900).endswith("…") and len(d.truncate("x" * 900)) <= d.DESCRIPTION_MAX_CHARS
    assert d.truncate("short") == "short"


def test_build_import_description_civitai_and_huggingface():
    civ = {"civitai": {"description": "<p>Retro <i>fantasy</i> art style.</p>" + "<p>More text. </p>" * 200,
                       "base_model": "MiniMax H3"}}
    text = d.build_import_description(kind="lora", base_model="MiniMax H3", source_metadata=civ)
    assert text.startswith("LoRA for MiniMax H3, imported from Civitai. Retro fantasy art style.")
    assert "<" not in text and len(text) <= d.DESCRIPTION_MAX_CHARS
    card = "---\nlicense: apache-2.0\n---\n# Cool model\n\nA **fast** video model. See [docs](http://x.y).\n"
    hf = d.build_import_description(kind="model", base_model="MiniMax-H3",
                                    source_metadata={"huggingface": {"card": card}})
    assert hf == "Video model for MiniMax-H3, imported from Hugging Face. Cool model A fast video model. See docs."
    none = d.build_import_description(kind="lora", base_model=None, source_metadata={})
    assert none == "LoRA, imported from a local file."


def test_every_pack_row_has_a_builtin_description():
    keys = [s["machine_key"] for s in _generator_specs()] + [s["machine_key"] for s in COMPANION_SPECS] \
        + [s["machine_key"] for s in IMAGE_MODEL_PACK] + [s["machine_key"] for s in AUDIO_TOOL_PACK]
    assert len(keys) == len(set(keys)) == 6 + 3 + 7 + 7
    for key in keys:
        text = d.builtin_description(key)
        assert text and 40 < len(text) <= 400, key
    assert "character" in d.builtin_description("flux1_dev").lower()
    assert "first" in d.builtin_description("minimax_h3_turbo4_fl2va").lower()
    assert set(d.BUILTIN_DESCRIPTIONS) == set(keys)  # no stale entries


# --- PATCH and schemas -----------------------------------------------------------------------------------------

async def _lora(db_session, owner, **kw):
    row = LoRARegistry(name=kw.pop("name", "l1"), display_name="L1", architecture="minimax_h3",
                       storage_path="/x/l1.safetensors", added_by=owner.id, owner_id=owner.id, **kw)
    db_session.add(row)
    await db_session.commit()
    return row


@pytest.mark.asyncio
async def test_patch_description_on_models_and_loras(client, db_session, tmp_path, monkeypatch):
    admin = await make_user(db_session)
    await db_session.commit()
    await seed_h3_pack(db_session, admin, tmp_path, monkeypatch)
    model = (await db_session.execute(select(ModelRegistry).where(
        ModelRegistry.machine_key == "minimax_h3_turbo4_fl2va"))).scalar_one()
    lora = await _lora(db_session, admin)
    act_as(admin)

    got = (await client.get(f"/api/models/{model.id}")).json()
    assert "first/last-frame" in got["description"]
    resp = await client.patch(f"/api/models/{model.id}", json={"description": "  My own words.  "})
    assert resp.status_code == 200 and resp.json()["description"] == "My own words."
    assert (await client.get(f"/api/models/{model.id}")).json()["description"] == "My own words."
    listed = (await client.get("/api/models/")).json()["items"]
    assert any(m["id"] == model.id and m["description"] == "My own words." for m in listed)

    assert (await client.get(f"/api/loras/{lora.id}")).json()["description"] is None
    resp = await client.patch(f"/api/loras/{lora.id}", json={"description": "Moody neon look."})
    assert resp.status_code == 200 and resp.json()["description"] == "Moody neon look."
    assert (await client.get("/api/loras/")).json()["items"][0]["description"] == "Moody neon look."
    # an empty string clears it on purpose; other fields are left alone
    cleared = (await client.patch(f"/api/loras/{lora.id}", json={"description": ""})).json()
    assert cleared["description"] == "" and cleared["display_name"] == "L1"
    assert (await client.patch(f"/api/loras/{lora.id}", json={"display_name": "L1b"})).json()["description"] == ""
    too_long = await client.patch(f"/api/loras/{lora.id}", json={"description": "x" * 2001})
    assert too_long.status_code == 422

    # a non-owner cannot edit someone else's private LoRA
    other = await make_user(db_session, role="user")
    private = await _lora(db_session, admin, name="l2", visibility="user")
    act_as(other)
    assert (await client.patch(f"/api/loras/{private.id}", json={"description": "mine now"})).status_code in (403, 404)


@pytest.mark.asyncio
async def test_register_endpoints_accept_description(client, db_session):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    resp = await client.post("/api/loras/", json={
        "name": "manual", "display_name": "Manual", "architecture": "minimax_h3", "storage_path": "/x/m.safetensors",
        "description": "Added by hand."})
    assert resp.status_code == 201 and resp.json()["description"] == "Added by hand."


# --- import population -----------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_import_fills_description_from_civitai_text(client, db_session, test_engine, lib, tmp_path,  # noqa: F811
                                                          monkeypatch):
    admin, eng = await _engineer(db_session)
    await seed_h3_pack(db_session, admin, tmp_path / "h3", monkeypatch)
    src = lib / "retro.safetensors"
    h3_lora(src)
    act_as(eng)
    iid = (await client.post("/api/models/imports", json={"source": "local", "local_path": str(src)})).json()[
        "import_id"]
    with _sync(test_engine) as s:
        pipeline.run_import(s, iid)
        imp = s.get(ModelImport, iid)
        imp.source_metadata = {**imp.source_metadata, "civitai": {
            "model_name": "Retro Fantasy", "base_model": "MiniMax H3", "trained_words": ["retr0Fantasy"],
            "description": "<p>A <strong>retro fantasy</strong> art style.</p><p>Use weight&nbsp;1.0.</p>"}}
        s.commit()
        assert pipeline.run_safety_gate(s, iid, runtime_factory=fake_runtime()) is True
        row = s.get(LoRARegistry, s.get(ModelImport, iid).lora_id)
        assert row.description == ("LoRA for MiniMax H3, imported from Civitai. "
                                   "A retro fantasy art style. Use weight 1.0.")


@pytest.mark.asyncio
async def test_import_description_option_wins_and_local_import_gets_a_lead(client, db_session, test_engine, lib,  # noqa: F811
                                                                           tmp_path, monkeypatch):
    admin, eng = await _engineer(db_session)
    await seed_h3_pack(db_session, admin, tmp_path / "h3", monkeypatch)
    act_as(eng)
    ids = {}
    for name, extra in (("mine", {"description": "Written by me."}), ("plain", {})):
        src = lib / f"{name}.safetensors"
        h3_lora(src)
        ids[name] = (await client.post("/api/models/imports", json={
            "source": "local", "local_path": str(src), **extra})).json()["import_id"]
    with _sync(test_engine) as s:
        for name, iid in ids.items():
            pipeline.run_import(s, iid)
            assert pipeline.run_safety_gate(s, iid, runtime_factory=fake_runtime()) is True
        mine = s.get(LoRARegistry, s.get(ModelImport, ids["mine"]).lora_id)
        plain = s.get(LoRARegistry, s.get(ModelImport, ids["plain"]).lora_id)
        assert mine.description == "Written by me."
        assert plain.description == "LoRA for MiniMax H3, imported from a local file."


# --- seeding is idempotent and never overwrites an edit ---------------------------------------------------------

@pytest.mark.asyncio
async def test_seeds_fill_only_when_empty(client, db_session, tmp_path, monkeypatch):
    admin = await make_user(db_session)
    await db_session.commit()
    images = tmp_path / "images"
    (images / "Z-Image-Turbo").mkdir(parents=True)
    monkeypatch.setattr(get_settings(), "IMAGE_MODEL_ROOT", str(images))
    audio = tmp_path / "audio"
    (audio / "Kokoro-82M").mkdir(parents=True)
    (audio / "Kokoro-82M" / "w.bin").write_bytes(b"x")
    monkeypatch.setattr(get_settings(), "AUDIO_MODEL_ROOT", str(audio))

    async def row(key):
        return (await db_session.execute(select(ModelRegistry).where(ModelRegistry.machine_key == key))).scalar_one()

    await seed_image_registry(db_session, admin.id)
    await seed_audio_registry(db_session, admin.id)
    await seed_h3_pack(db_session, admin, tmp_path / "h3", monkeypatch)
    for key in ("z_image_turbo", "flux1_dev", "kokoro_82m", "relayvsr_x2", "minimax_h3_quality_ref2va",
                "minimax_h3_text_encoder"):
        assert (await row(key)).description == d.BUILTIN_DESCRIPTIONS[key], key

    z = await row("z_image_turbo")
    z.description = "My notes on Z-Image."
    k = await row("kokoro_82m")
    k.description = ""  # cleared on purpose
    f = await row("flux1_dev")
    f.description = None  # empty: gets filled again
    await db_session.commit()
    for _ in range(2):  # idempotent
        await seed_image_registry(db_session, admin.id)
        await seed_audio_registry(db_session, admin.id)
        await seed_h3_pack(db_session, admin, tmp_path / "h3", monkeypatch)
        await db_session.commit()
        for obj in (z, k, f):
            await db_session.refresh(obj)
        assert z.description == "My notes on Z-Image."
        assert k.description == ""
        assert f.description == d.BUILTIN_DESCRIPTIONS["flux1_dev"]
    total = (await db_session.execute(select(ModelRegistry))).scalars().all()
    assert len(total) == len({m.machine_key for m in total})  # no duplicates from re-seeding


# --- backfill --------------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_backfill_civitai_character_and_generic_loras(client, db_session):
    admin = await make_user(db_session)
    await db_session.commit()
    from backend.models.job import Job

    retro = await _lora(db_session, admin, name="retro", base_model="MiniMax H3")
    job = Job(project_id=None, user_id=admin.id, type="model_import", source_entity_type="library",
              source_entity_id="import", celery_queue="import_cpu", priority="normal")
    db_session.add(job)
    await db_session.flush()
    db_session.add(ModelImport(job_id=job.id, imported_by=admin.id, source="civitai", lora_id=retro.id,
                               source_metadata={"civitai": {"description": "<p>Painterly <b>retro</b> fantasy.</p>",
                                                            "base_model": "MiniMax H3"}}))
    flux = await _lora(db_session, admin, name="DEB", base_model="FLUX.1 Dev")
    plain = await _lora(db_session, admin, name="plain", base_model=None)
    typed = await _lora(db_session, admin, name="typed", description="Hand written.")
    cleared = await _lora(db_session, admin, name="cleared", description="")
    character = Character(owner_id=admin.id, name="Deb", description="Deb")
    db_session.add(character)
    await db_session.flush()
    db_session.add(CharacterLoRA(character_id=character.id, lora_id=flux.id, trigger="DEB", base_model="FLUX.1 Dev"))
    model = ModelRegistry(name="mystery", display_name="Mystery", type="video", architecture="minimax_h3",
                          vram_floor_mb=0, vram_recommended_mb=0, storage_path="/x", added_by=admin.id)
    db_session.add(model)
    await db_session.commit()

    counts = await d.backfill_descriptions(db_session)
    await db_session.commit()
    assert counts["models"] == 1 and counts["loras"] >= 3  # earlier tests in this module leave rows without text
    for r in (retro, flux, plain, typed, cleared, model):
        await db_session.refresh(r)
    assert retro.description == "LoRA for MiniMax H3, imported from Civitai. Painterly retro fantasy."
    assert flux.description == "Character LoRA for Deb (FLUX.1 Dev)."
    assert plain.description.startswith("LoRA for minimax_h3.") and model.description.startswith("Video model")
    assert typed.description == "Hand written." and cleared.description == ""
    assert await d.backfill_descriptions(db_session) == {"models": 0, "loras": 0}  # idempotent


@pytest.mark.asyncio
async def test_adding_a_character_lora_writes_its_description(client, db_session, tmp_path, monkeypatch):
    admin = await make_user(db_session)
    await db_session.commit()
    act_as(admin)
    character_id = (await client.post("/api/characters/", json={"name": "Lance", "description": "Lance"})).json()["id"]
    link = await client.post(f"/api/characters/{character_id}/loras", json={
        "name": "LANCE", "storage_path": "FRIENDS/LANCE.safetensors", "trigger": "LANCE", "base_model": "FLUX.1 Dev"})
    assert link.status_code == 201, link.text
    rows = (await client.get("/api/loras/")).json()["items"]
    assert [r["description"] for r in rows if r["name"] == "LANCE"] == ["Character LoRA for Lance (FLUX.1 Dev)."]
