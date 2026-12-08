"""Repo-relative path resolution for model and storage settings (owner decision, December 8, 2026).

A fresh install keeps every model-related folder inside the clone. A setting that is empty or relative is resolved
against the repository root (the folder that holds `backend/`), never against the process working directory, so the
API, the Celery workers and the seed agree wherever they are started. An absolute value in .env (for example a
folder on another disk) is kept exactly as written.
"""
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Default layout of a fresh clone. Relative to REPO_ROOT.
DEFAULT_LAYOUT: dict[str, str] = {
    "STORAGE_BASE_PATH": "storage",
    "H3_MODEL_DIR": "models/h3",
    "H3_CONVERTED_DIR": "models/h3-converted",
    "IMAGE_MODEL_ROOT": "models/image",
    "AUDIO_MODEL_ROOT": "models/audio",
    "UPSCALER_MODEL_DIR": "models/upscalers/RelayVSR_X2",
    "FLUX1_DEV_DIR": "models/flux1-dev",
    "FLUX_LORA_ROOT": "models/loras/flux",
    # Empty: derived from the resolved STORAGE_BASE_PATH (storage/library and storage/import_staging), so an install
    # that moves its storage elsewhere keeps these beside it.
    "LIBRARY_STORAGE_DIR": "",
    "IMPORT_STAGING_DIR": "",
    # Empty: <repo>/models and <repo>/storage plus the configured storage and H3 folders (library_paths.py).
    "LIBRARY_ALLOWED_ROOTS": "",
}

# Single-path settings resolved against the repo root when relative.
REPO_RELATIVE_PATH_KEYS = (
    "STORAGE_BASE_PATH", "H3_MODEL_DIR", "H3_CONVERTED_DIR", "IMAGE_MODEL_ROOT", "AUDIO_MODEL_ROOT",
    "UPSCALER_MODEL_DIR", "FLUX1_DEV_DIR", "FLUX_LORA_ROOT", "LIBRARY_STORAGE_DIR", "IMPORT_STAGING_DIR",
    "PHASE0_RESULTS_DIR",
)
# Comma-separated lists of paths.
REPO_RELATIVE_PATH_LIST_KEYS = ("LIBRARY_ALLOWED_ROOTS",)


def resolve_repo_path(value: str | os.PathLike | None, default: str = "") -> str:
    """Absolute path for a configured value.

    - empty or None: `default` (itself resolved), or "" when there is no default
    - absolute, or starting with ~: expanded and returned unchanged otherwise
    - relative: joined to the repository root
    """
    text = "" if value is None else os.fspath(value).strip()
    if not text:
        if not default:
            return ""
        return resolve_repo_path(default)
    expanded = os.path.expanduser(text)
    if os.path.isabs(expanded):
        return expanded
    return os.path.normpath(os.path.join(str(REPO_ROOT), expanded))


def resolve_repo_path_list(value: str) -> str:
    """Comma-separated paths, each resolved with resolve_repo_path; empty entries dropped."""
    parts = [resolve_repo_path(p) for p in (value or "").split(",") if p.strip()]
    return ",".join(parts)


def default_layout(root: Path | str | None = None) -> list[tuple[str, str, str]]:
    """(setting, absolute folder, relative folder) for every folder a fresh install creates."""
    base = Path(root) if root else REPO_ROOT
    rows = []
    for key, rel in DEFAULT_LAYOUT.items():
        if not rel:
            continue
        rows.append((key, str(base / rel), rel))
    storage_rel = DEFAULT_LAYOUT["STORAGE_BASE_PATH"]
    rows.append(("LIBRARY_STORAGE_DIR", str(base / storage_rel / "library"), f"{storage_rel}/library"))
    rows.append(("IMPORT_STAGING_DIR", str(base / storage_rel / "import_staging"), f"{storage_rel}/import_staging"))
    return rows


# Import quantization Python (ModelOpt). Empty IMPORT_QUANT_PYTHON: the installer's import venv in the clone first
# (scripts/install.sh builds .venvs/import), then the older developer location.
IMPORT_QUANT_PYTHON_CANDIDATES = (".venvs/import/bin/python", "~/.venvs/aimm-modelopt/bin/python")


def import_quant_python_candidates(configured: str | None) -> list[str]:
    """IMPORT_QUANT_PYTHON when set (relative to the repo root if relative); otherwise the defaults in order."""
    if configured and configured.strip():
        return [resolve_repo_path(configured)]
    return [resolve_repo_path(c) for c in IMPORT_QUANT_PYTHON_CANDIDATES]


def resolve_import_quant_python(configured: str | None) -> str:
    """The python that runs ModelOpt quantization: the configured one, else the first default that exists, else the
    first default (so the error names the installer's location)."""
    cands = import_quant_python_candidates(configured)
    return next((c for c in cands if Path(c).exists()), cands[0])
