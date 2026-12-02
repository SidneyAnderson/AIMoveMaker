"""Import Model pipeline (PRD addendum v1.4 Section A6.2; H3 only per v1.5)."""
from pathlib import Path

from backend.config import get_settings


def staging_dir() -> Path:
    s = get_settings()
    return Path(s.IMPORT_STAGING_DIR or Path(s.STORAGE_BASE_PATH) / "import_staging").expanduser()


def library_dir() -> Path:
    s = get_settings()
    return Path(s.LIBRARY_STORAGE_DIR or Path(s.STORAGE_BASE_PATH) / "library").expanduser()
