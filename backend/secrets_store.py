"""Shared provider secrets (PRD addendum v1.4 Section A4.5, SECRET-01 to SECRET-05).

- Admin secrets live in a server `.env` file (ADMIN_ENV_FILE) with mode 0600, written atomically. Under WSL 2 the
  file must be on the Linux filesystem, where POSIX permissions hold (SECRET-01); `permissions_ok` reports it.
- Optional per-user overrides (USER_SECRETS_DIR/<user_id>.env, mode 0600) for keys that are safe to override:
  Civitai and Hugging Face (SECRET-03). Vast.ai, SMTP and OAuth secrets stay Admin-only.
- Resolution (SECRET-04): process environment > the acting user's override > Admin `.env`.
- Values are never returned or logged; callers get `is_set` and `source` only (SECRET-03, SECRET-05, v1 §8.4).
"""
import os
import re
import stat
import tempfile
from pathlib import Path

from backend.config import get_settings

SECRET_KEYS: tuple[str, ...] = (
    "VASTAI_API_KEY", "CIVITAI_API_KEY", "HF_TOKEN", "SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD",
    "SMTP_FROM_ADDRESS", "GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET", "DISCORD_OAUTH_CLIENT_ID",
    "DISCORD_OAUTH_CLIENT_SECRET", "ELEVENLABS_API_KEY", "SUNO_API_KEY", "LLM_API_KEY",
)
USER_OVERRIDABLE: frozenset[str] = frozenset({"CIVITAI_API_KEY", "HF_TOKEN"})
# v1 Setting keys that held secrets (seed.py REQUIRED_SETTINGS) map onto these names.
SETTING_KEY_TO_SECRET = {k.lower(): k for k in SECRET_KEYS}

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$")


class SecretKeyError(ValueError):
    pass


def _check_key(key: str, user_scope: bool = False) -> str:
    key = key.upper()
    if key not in SECRET_KEYS:
        raise SecretKeyError(f"Unknown secret '{key}'")
    if user_scope and key not in USER_OVERRIDABLE:
        raise SecretKeyError(f"'{key}' cannot be overridden per user")
    return key


def admin_env_path() -> Path:
    return Path(os.path.expanduser(get_settings().ADMIN_ENV_FILE))


def user_env_path(user_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", user_id):
        raise SecretKeyError("invalid user id")
    return Path(os.path.expanduser(get_settings().USER_SECRETS_DIR)) / f"{user_id}.env"


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        text = path.read_text()
    except OSError:
        return values
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        m = _LINE.match(line)
        if m:
            v = m.group(2)
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            values[m.group(1)] = v
    return values


def _write_env_key(path: Path, key: str, value: str | None) -> None:
    """Set or remove one KEY in an env file, keeping every other line. Atomic replace, mode 0600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        lines = path.read_text().splitlines()
    except OSError:
        lines = []
    out, done = [], False
    for line in lines:
        m = _LINE.match(line)
        if m and m.group(1) == key and not line.lstrip().startswith("#"):
            if value is not None and not done:
                out.append(f"{key}={value}")
                done = True
            continue
        out.append(line)
    if value is not None and not done:
        out.append(f"{key}={value}")
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".env.", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600) if hasattr(os, "fchmod") else None
        with os.fdopen(fd, "w") as fh:
            fh.write("\n".join(out) + ("\n" if out else ""))
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def permissions_ok(path: Path) -> bool | None:
    """True when the file is 0600 (owner read/write only); None when it does not exist."""
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None
    return mode & 0o077 == 0


def set_admin_secret(key: str, value: str | None) -> None:
    _write_env_key(admin_env_path(), _check_key(key), value or None)


def set_user_secret(user_id: str, key: str, value: str | None) -> None:
    _write_env_key(user_env_path(user_id), _check_key(key, user_scope=True), value or None)


def resolve(key: str, user_id: str | None = None) -> tuple[str | None, str]:
    """(value, source) with source in process_env, user_override, server_env, unset. For server-side use only."""
    key = _check_key(key)
    if os.environ.get(key):
        return os.environ[key], "process_env"
    if user_id and key in USER_OVERRIDABLE:
        v = read_env_file(user_env_path(user_id)).get(key)
        if v:
            return v, "user_override"
    v = read_env_file(admin_env_path()).get(key)
    if v:
        return v, "server_env"
    return None, "unset"


def status_for(user_id: str | None = None) -> list[dict]:
    """Status rows for the API: never the value."""
    server = read_env_file(admin_env_path())
    user = read_env_file(user_env_path(user_id)) if user_id else {}
    rows = []
    for key in SECRET_KEYS:
        _, source = resolve(key, user_id)
        rows.append({"key": key, "is_set": source != "unset", "source": source,
                     "server_env_set": bool(server.get(key)), "user_overridable": key in USER_OVERRIDABLE,
                     "user_override_set": bool(user.get(key)) if key in USER_OVERRIDABLE else False})
    return rows
