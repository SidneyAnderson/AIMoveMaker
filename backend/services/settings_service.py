"""Settings service.

Phase 1 (v1.4 SECRET-01/02): secret settings no longer keep their value in the Setting table. Their value lives in
the Admin `.env` (backend/secrets_store.py); the Setting row stays as the catalog entry, with value always empty.
"""
from fastapi import HTTPException, status
from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend import secrets_store
from backend.models.setting import Setting


async def list_settings(
    db: AsyncSession, skip: int = 0, limit: int = 100
) -> tuple[list[Setting], int]:
    count_result = await db.execute(
        select(func.count()).select_from(Setting).where(Setting.scope == "global")
    )
    total = count_result.scalar() or 0
    result = await db.execute(
        select(Setting)
        .where(Setting.scope == "global")
        .order_by(Setting.key)
        .offset(skip)
        .limit(limit)
    )
    return list(result.scalars().all()), total


def secret_is_set(setting: Setting) -> bool:
    """is_set for a secret row, from the secrets store (process env or Admin .env)."""
    key = secrets_store.SETTING_KEY_TO_SECRET.get(setting.key)
    if key is None:
        return bool(setting.value)
    return secrets_store.resolve(key)[1] != "unset"


async def update_setting(
    db: AsyncSession, key: str, value: str, user_id: str
) -> Setting:
    result = await db.execute(
        select(Setting).where(Setting.key == key, Setting.scope == "global")
    )
    setting = result.scalar_one_or_none()
    if setting is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Setting '{key}' not found",
        )
    secret_key = secrets_store.SETTING_KEY_TO_SECRET.get(key) if setting.is_secret else None
    if secret_key:
        secrets_store.set_admin_secret(secret_key, value)  # SECRET-02: never into Setting.value
        setting.value = ""
        logger.info("Secret updated in the Admin env file (value redacted)", extra={"key": secret_key})
    else:
        setting.value = value
    setting.updated_by = user_id
    await db.flush()
    return setting


async def move_setting_secrets_to_env(db: AsyncSession) -> int:
    """One-time move of v1 secret values out of the Setting table into the Admin .env. Returns rows moved.

    An existing .env value wins; the database copy is cleared either way.
    """
    rows = (await db.execute(select(Setting).where(Setting.is_secret == True))).scalars().all()  # noqa: E712
    moved = 0
    for s in rows:
        key = secrets_store.SETTING_KEY_TO_SECRET.get(s.key)
        if not key or not s.value:
            continue
        if not secrets_store.read_env_file(secrets_store.admin_env_path()).get(key):
            secrets_store.set_admin_secret(key, s.value)
        s.value = ""
        moved += 1
    await db.flush()
    return moved
