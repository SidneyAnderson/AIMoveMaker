"""Secrets (v1.4 A4.5, A4.7): Admin .env 0600, is_set only, user overrides, resolution order, v1 settings path."""
import stat

import pytest
from sqlalchemy import select

from backend import secrets_store
from backend.config import get_settings
from backend.models.setting import Setting
from backend.services.settings_service import move_setting_secrets_to_env
from backend.tests.conftest import act_as, make_user

FAKE = "sk-test-0123456789abcdef"  # test value, not a real key


@pytest.fixture
def secret_files(tmp_path, monkeypatch):
    for key in secrets_store.SECRET_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(get_settings(), "ADMIN_ENV_FILE", str(tmp_path / "admin.env"))
    monkeypatch.setattr(get_settings(), "USER_SECRETS_DIR", str(tmp_path / "users"))
    (tmp_path / "admin.env").write_text("# admin secrets\nDATABASE_URL=sqlite:///x\n")
    return tmp_path


@pytest.mark.asyncio
async def test_admin_secret_is_set_only(client, db_session, secret_files):
    admin = await make_user(db_session)
    user = await make_user(db_session, role="user")
    db_session.add(Setting(key="civitai_api_key", value="", value_type="string", scope="global",
                           description="Civitai API key", is_secret=True, updated_by=admin.id))
    await db_session.commit()

    act_as(admin)
    resp = await client.put("/api/settings/secrets/CIVITAI_API_KEY", json={"value": FAKE})
    assert resp.status_code == 200 and resp.json()["source"] == "server_env"
    env = secret_files / "admin.env"
    assert f"CIVITAI_API_KEY={FAKE}" in env.read_text() and "DATABASE_URL=sqlite:///x" in env.read_text()
    assert stat.S_IMODE(env.stat().st_mode) == 0o600

    listing = await client.get("/api/settings/secrets")
    assert FAKE not in listing.text and listing.json()["env_file_permissions_ok"] is True
    settings = await client.get("/api/settings/")
    row = next(i for i in settings.json()["items"] if i["key"] == "civitai_api_key")
    assert row["is_set"] is True and row["value"] is None and FAKE not in settings.text  # A4.7

    act_as(user)
    assert (await client.get("/api/settings/secrets")).status_code == 403
    assert (await client.put("/api/settings/secrets/HF_TOKEN", json={"value": "x"})).status_code == 403


@pytest.mark.asyncio
async def test_user_override_and_resolution_order(client, db_session, secret_files, monkeypatch):
    user = await make_user(db_session, role="user")
    await db_session.commit()
    secrets_store.set_admin_secret("HF_TOKEN", "server-value")
    act_as(user)
    resp = await client.put("/api/me/secrets/HF_TOKEN", json={"value": "user-value"})
    assert resp.status_code == 200 and resp.json()["source"] == "user_override"
    assert "user-value" not in resp.text
    assert secrets_store.resolve("HF_TOKEN", user.id) == ("user-value", "user_override")
    assert secrets_store.resolve("HF_TOKEN") == ("server-value", "server_env")
    monkeypatch.setenv("HF_TOKEN", "deploy-value")
    assert secrets_store.resolve("HF_TOKEN", user.id) == ("deploy-value", "process_env")
    resp = await client.put("/api/me/secrets/VASTAI_API_KEY", json={"value": "x"})
    assert resp.status_code == 422  # Admin-only key (SECRET-03)
    mine = (await client.get("/api/me/secrets")).json()["items"]
    assert {r["key"] for r in mine} == {"CIVITAI_API_KEY", "HF_TOKEN"}


@pytest.mark.asyncio
async def test_v1_settings_patch_and_db_values_move_to_env(client, db_session, secret_files):
    admin = await make_user(db_session)
    db_session.add_all([
        Setting(key="vastai_api_key", value="", value_type="string", scope="global", description="Vast",
                is_secret=True, updated_by=admin.id),
        Setting(key="suno_api_key", value="old-db-value", value_type="string", scope="global",
                description="Suno", is_secret=True, updated_by=admin.id),
    ])
    await db_session.commit()
    act_as(admin)
    resp = await client.patch("/api/settings/vastai_api_key", json={"value": FAKE})
    assert resp.status_code == 200 and resp.json()["is_set"] is True and FAKE not in resp.text
    assert (await db_session.execute(select(Setting.value).where(Setting.key == "vastai_api_key"))).scalar() == ""

    assert await move_setting_secrets_to_env(db_session) >= 1
    await db_session.commit()
    assert secrets_store.resolve("SUNO_API_KEY") == ("old-db-value", "server_env")
    assert (await db_session.execute(select(Setting.value).where(Setting.key == "suno_api_key"))).scalar() == ""
