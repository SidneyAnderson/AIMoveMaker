"""Library path allow-list (PRD addendum v1.4 INSTALL-06, A14.3).

Paths in API requests (scan roots, import paths) must resolve inside a configured root; anything else, including
`..` and symlink escapes, is rejected with error_code `path_traversal`.
"""
import os
from pathlib import Path

from fastapi import status

from backend.api_errors import raise_api_error
from backend.config import get_settings
from backend.repo_paths import REPO_ROOT


def allowed_roots() -> list[Path]:
    s = get_settings()
    roots = [r.strip() for r in s.LIBRARY_ALLOWED_ROOTS.split(",") if r.strip()]
    if not roots:
        # Default (owner decision, December 8, 2026): the clone's own models/ and storage/ folders, plus the
        # configured storage and H3 folders when they live elsewhere.
        roots = [str(REPO_ROOT / "models"), str(REPO_ROOT / "storage"),
                 str(Path(s.STORAGE_BASE_PATH) / "models"), s.STORAGE_BASE_PATH,
                 s.H3_MODEL_DIR, s.H3_CONVERTED_DIR]
    seen: set[str] = set()
    roots = [r for r in roots if r and not (r in seen or seen.add(r))]
    return [Path(os.path.realpath(r)) for r in roots if r]


def is_allowed(path: str) -> bool:
    real = Path(os.path.realpath(path))
    return any(real == root or root in real.parents for root in allowed_roots())


def validate_library_path(path: str) -> str:
    if not path or not os.path.isabs(path) or not is_allowed(path):
        raise_api_error(status.HTTP_422_UNPROCESSABLE_ENTITY, "path_traversal",
                        "The path is outside the configured library roots.")
    return os.path.realpath(path)
