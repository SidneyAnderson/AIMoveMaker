"""Secrets API (v1.4 A4.5). Values go in; only is_set / source come out."""
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from backend import secrets_store
from backend.api_errors import raise_api_error
from backend.dependencies import get_current_active_user, require_admin
from backend.models.user import User

router = APIRouter(tags=["Secrets"])


class SecretValue(BaseModel):
    value: str


def _row(key: str, user_id: str | None = None) -> dict:
    return next(r for r in secrets_store.status_for(user_id) if r["key"] == key.upper())


def _guard(fn, *args):
    try:
        fn(*args)
    except secrets_store.SecretKeyError as exc:
        raise_api_error(422, "secret_not_configured", str(exc))


@router.get("/settings/secrets")
async def list_admin_secrets(admin: Annotated[User, Depends(require_admin)]):
    path = secrets_store.admin_env_path()
    return {"items": secrets_store.status_for(None), "env_file_permissions_ok": secrets_store.permissions_ok(path)}


@router.put("/settings/secrets/{key}")
async def set_admin_secret(key: str, body: SecretValue, admin: Annotated[User, Depends(require_admin)]):
    _guard(secrets_store.set_admin_secret, key, body.value)
    return _row(key)


@router.delete("/settings/secrets/{key}")
async def clear_admin_secret(key: str, admin: Annotated[User, Depends(require_admin)]):
    _guard(secrets_store.set_admin_secret, key, None)
    return _row(key)


@router.get("/me/secrets")
async def list_my_secrets(user: Annotated[User, Depends(get_current_active_user)]):
    return {"items": [r for r in secrets_store.status_for(user.id) if r["user_overridable"]]}


@router.put("/me/secrets/{key}")
async def set_my_secret(key: str, body: SecretValue, user: Annotated[User, Depends(get_current_active_user)]):
    _guard(secrets_store.set_user_secret, user.id, key, body.value)
    return _row(key, user.id)


@router.delete("/me/secrets/{key}")
async def clear_my_secret(key: str, user: Annotated[User, Depends(get_current_active_user)]):
    _guard(secrets_store.set_user_secret, user.id, key, None)
    return _row(key, user.id)
