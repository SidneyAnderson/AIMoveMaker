"""Shared test fixtures for the AI Movie Maker test suite."""
import asyncio
import os
import subprocess
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

# A real install keeps its database and storage paths in the repo's .env. Environment variables win over that file,
# so these are set before any backend module is imported: no test can open or write the real database or storage.
_TEST_HOME = Path(tempfile.mkdtemp(prefix="aimm-tests-"))
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{(_TEST_HOME / 'default.db').as_posix()}"
os.environ["STORAGE_BASE_PATH"] = str(_TEST_HOME / "storage")
os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("SECRET_KEY", "test-secret")

import pytest  # noqa: E402
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from backend.database import get_db
from backend.main import app
from backend.models import *  # noqa: F401, F403 — register all models


@pytest.fixture(scope="session")
def event_loop():
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture(scope="module")
async def test_engine(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("db") / f"test_{uuid.uuid4().hex}.db"
    test_database_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    repo_root = Path(__file__).resolve().parents[2]

    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": test_database_url,
            "SECRET_KEY": "test-secret",
            "ENVIRONMENT": "test",
        }
    )
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr

    engine = create_async_engine(test_database_url, echo=False)
    yield engine
    await engine.dispose()


@pytest.fixture
async def db_session(test_engine):
    session_factory = async_sessionmaker(
        test_engine, class_=AsyncSession, expire_on_commit=False
    )
    async with session_factory() as session:
        yield session
        await session.rollback()


REAL_DISPATCH = None

# Deployment settings a developer's real .env may hold. Tests start from the shipped defaults, so a machine with a
# Vast.ai key, model folders or an LLM endpoint configured gives the same results as a clean one.
_DEPLOYMENT_DEFAULTS = {
    "VASTAI_SSH_KEY_PATH": "", "MINIMAX_AUTHORIZATION_RECORDED": False, "LLM_BASE_URL": "", "LLM_MODEL": "",
    "AUDIO_MODEL_ROOT": "", "H3_MODEL_DIR": "", "H3_CONVERTED_DIR": "", "IMAGE_MODEL_ROOT": "",
    "H3_CONTINUE_QUALITY_BASE": False, "UPSCALER_MODEL_DIR": "",
    "FLUX1_DEV_DIR": "", "FLUX_LORA_ROOT": "", "REF2VA_MULTI_CHARACTER_AVAILABLE": True,
    "FACE_PASS_KREA_AVAILABLE": False, "GPU_SLOW_MOUNTS": "",
    # The suite tests the multi-user auth paths; single-user tests turn MM_SINGLE_USER on themselves.
    "MM_SINGLE_USER": False,
}
# Paths a real install sets; tests get the value the code ships with.
_SHIPPED_DEFAULT_KEYS = ("LIBRARY_STORAGE_DIR", "LIBRARY_ALLOWED_ROOTS", "IMPORT_QUANT_PYTHON", "IMPORT_STAGING_DIR",
                         "LIGHTX2V_DIR", "UPSCALER_PYTHON")


@pytest.fixture(autouse=True)
def isolated_deployment_settings(monkeypatch, tmp_path_factory):
    """Keep the repo's real .env (secrets and local paths) out of the tests."""
    from backend.config import get_settings

    settings = get_settings()
    for key, value in _DEPLOYMENT_DEFAULTS.items():
        monkeypatch.setattr(settings, key, value)
    for key in _SHIPPED_DEFAULT_KEYS:
        monkeypatch.setattr(settings, key, type(settings).model_fields[key].default)
    empty_env = tmp_path_factory.mktemp("env") / ".env"
    empty_env.write_text("")
    monkeypatch.setattr(settings, "ADMIN_ENV_FILE", str(empty_env))


@pytest.fixture(autouse=True)
def no_real_card_reading(monkeypatch):
    """The CI runner has the real GPU: keep NVML's whole-card free VRAM out of tests that fake torch's."""
    from backend import model_manager

    monkeypatch.setattr(model_manager, "card_free_bytes", lambda: None)


@pytest.fixture(autouse=True)
def dispatched(monkeypatch):
    """Record Celery dispatches instead of needing Redis. Tests that need the real path restore REAL_DISPATCH."""
    global REAL_DISPATCH
    from backend import task_dispatch

    REAL_DISPATCH = REAL_DISPATCH or task_dispatch.dispatch
    calls: list[dict] = []
    monkeypatch.setattr(task_dispatch, "dispatch",
                        lambda name, args, queue, priority=None: calls.append(
                            {"task": name, "args": args, "queue": queue, "priority": priority}))
    return calls


@pytest.fixture
async def h3_profile(db_session):
    """The shipped h3_default workflow profile (seeded by migration c4e1a9b2d7f3)."""
    from sqlalchemy import select

    from backend.models.workflow_profile import WorkflowProfile

    result = await db_session.execute(select(WorkflowProfile).where(WorkflowProfile.profile_key == "h3_default"))
    return result.scalar_one()


def h3_lock(profile) -> dict:
    """create_project kwargs for an H3 project (v1.5)."""
    return {"core_video_model": "minimax_h3", "workflow_profile_id": profile.id}


async def make_user(db_session, role: str = "admin", email: str | None = None):
    from backend.models.user import User

    user = User(
        id=str(uuid.uuid4()),
        email=email or f"{uuid.uuid4().hex[:8]}@example.test",
        full_name=role.title(),
        password_hash=None,
        global_role="admin" if role == "admin" else "user",
        is_active=True,
        approval_state="approved",
        force_password_change=False,
    )
    db_session.add(user)
    await db_session.flush()
    return user


async def seed_h3_pack(db_session, admin, tmp_path, monkeypatch, skip: tuple[str, ...] = (),
                       minimax_authorized: bool = True):
    """Seed the H3 registry pack against fake files in tmp_path and the committed Phase 0 results."""
    from backend.config import get_settings
    from backend.h3_registry import COMPANION_SPECS, _generator_specs, seed_h3_registry

    monkeypatch.setattr(get_settings(), "MINIMAX_AUTHORIZATION_RECORDED", minimax_authorized)

    conv, repo = tmp_path / "converted", tmp_path / "MiniMax-H3"
    for spec in [*_generator_specs(), *COMPANION_SPECS]:
        if spec["machine_key"] in skip:
            continue
        target = conv / spec["converted_rel"] if "converted_rel" in spec else repo / spec["model_rel"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if "converted_rel" in spec:
            target.write_bytes(b"x")
        else:
            target.mkdir(exist_ok=True)
    monkeypatch.setattr(get_settings(), "H3_CONVERTED_DIR", str(conv))
    monkeypatch.setattr(get_settings(), "H3_MODEL_DIR", str(repo))
    counts = await seed_h3_registry(db_session, admin.id)
    await db_session.commit()
    return counts


def act_as(user) -> None:
    """Make the API treat requests as coming from `user` (cleared by the client fixture)."""
    from backend.dependencies import get_current_active_user

    async def _override():
        return user

    app.dependency_overrides[get_current_active_user] = _override


@pytest.fixture
async def client(test_engine):
    session_factory = async_sessionmaker(
        test_engine, class_=AsyncSession, expire_on_commit=False
    )

    async def override_get_db():
        async with session_factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = override_get_db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c

    app.dependency_overrides.clear()
