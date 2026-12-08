"""Repo-relative default layout (owner decision, December 8, 2026) and the import quantization Python."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from backend import repo_paths
from backend.config import Settings
from backend.library_paths import allowed_roots
from backend.repo_paths import REPO_ROOT, resolve_import_quant_python, resolve_repo_path

KEYS = ("STORAGE_BASE_PATH", "H3_MODEL_DIR", "H3_CONVERTED_DIR", "IMAGE_MODEL_ROOT", "AUDIO_MODEL_ROOT",
        "UPSCALER_MODEL_DIR", "FLUX1_DEV_DIR", "FLUX_LORA_ROOT", "LIBRARY_STORAGE_DIR", "IMPORT_STAGING_DIR",
        "LIBRARY_ALLOWED_ROOTS", "IMPORT_QUANT_PYTHON")

EXPECTED_DEFAULTS = {
    "STORAGE_BASE_PATH": "storage",
    "H3_MODEL_DIR": "models/h3",
    "H3_CONVERTED_DIR": "models/h3-converted",
    "IMAGE_MODEL_ROOT": "models/image",
    "AUDIO_MODEL_ROOT": "models/audio",
    "UPSCALER_MODEL_DIR": "models/upscalers/RelayVSR_X2",
    "FLUX1_DEV_DIR": "models/flux1-dev",
    "FLUX_LORA_ROOT": "models/loras/flux",
}


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    """A Settings built as on a fresh clone: no path keys in the environment, an empty .env."""
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    empty = tmp_path / "empty.env"
    empty.write_text("")
    return {"_env_file": str(empty)}


def test_fresh_defaults_are_inside_the_clone(clean_env, monkeypatch, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    s = Settings(**clean_env)
    for key, rel in EXPECTED_DEFAULTS.items():
        assert getattr(s, key) == str(REPO_ROOT / rel), key
    # Derived under the resolved storage folder
    from backend.importer import library_dir, staging_dir

    monkeypatch.setattr("backend.importer.get_settings", lambda: s)
    assert library_dir() == REPO_ROOT / "storage" / "library"
    assert staging_dir() == REPO_ROOT / "storage" / "import_staging"


def test_relative_values_resolve_against_repo_root_not_cwd(clean_env, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("H3_MODEL_DIR", "weights/h3")
    monkeypatch.setenv("STORAGE_BASE_PATH", "./data-store")
    monkeypatch.setenv("FLUX_LORA_ROOT", "models/loras/../flux-loras")
    s = Settings(**clean_env)
    assert s.H3_MODEL_DIR == str(REPO_ROOT / "weights" / "h3")
    assert s.STORAGE_BASE_PATH == str(REPO_ROOT / "data-store")
    assert s.FLUX_LORA_ROOT == str(REPO_ROOT / "models" / "flux-loras")


def test_absolute_overrides_are_kept(clean_env, monkeypatch, tmp_path):
    absolute = {
        "STORAGE_BASE_PATH": "/home/sid/aimm-data/storage",
        "H3_MODEL_DIR": "/mnt/a/CodeModels/models/MiniMax-H3",
        "FLUX1_DEV_DIR": "/mnt/a/CodeModels/models/FLUX.1-dev",
        "FLUX_LORA_ROOT": "/mnt/a/AIModelsProd/loras/FLUX",
        "LIBRARY_STORAGE_DIR": "/mnt/a/models/AIMoveMaker/library/models",
        "LIBRARY_ALLOWED_ROOTS": "/mnt/d/AI_Projects/AIMoveMaker/library,/mnt/a/CodeModels/models",
    }
    for key, value in absolute.items():
        monkeypatch.setenv(key, value)
    s = Settings(**clean_env)
    for key, value in absolute.items():
        assert getattr(s, key) == value, key


def test_tilde_is_expanded_to_home(clean_env, monkeypatch):
    monkeypatch.setenv("AUDIO_MODEL_ROOT", "~/audio-models")
    s = Settings(**clean_env)
    assert s.AUDIO_MODEL_ROOT == os.path.expanduser("~/audio-models")


def test_clone_env_file_is_read_whatever_the_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert Path(Settings.model_config["env_file"]) == REPO_ROOT / ".env"


def test_default_allowed_roots_include_clone_models_and_storage(clean_env, monkeypatch):
    s = Settings(**clean_env)
    monkeypatch.setattr("backend.library_paths.get_settings", lambda: s)
    roots = allowed_roots()
    assert Path(os.path.realpath(REPO_ROOT / "models")) in roots
    assert Path(os.path.realpath(REPO_ROOT / "storage")) in roots


def test_configured_allowed_roots_replace_the_default(clean_env, monkeypatch):
    monkeypatch.setenv("LIBRARY_ALLOWED_ROOTS", "/mnt/a/CodeModels/models,lib")
    s = Settings(**clean_env)
    assert s.LIBRARY_ALLOWED_ROOTS == f"/mnt/a/CodeModels/models,{REPO_ROOT / 'lib'}"
    monkeypatch.setattr("backend.library_paths.get_settings", lambda: s)
    roots = [str(r) for r in allowed_roots()]
    assert str(Path(os.path.realpath("/mnt/a/CodeModels/models"))) in roots
    assert str(Path(os.path.realpath(REPO_ROOT / "models"))) not in roots


def test_env_example_ships_the_relative_defaults():
    text = (REPO_ROOT / ".env.example").read_text()
    for key, rel in EXPECTED_DEFAULTS.items():
        assert f"\n{key}={rel}\n" in text, key


def test_resolve_repo_path_helper(tmp_path):
    assert resolve_repo_path("") == ""
    assert resolve_repo_path("", "models/h3") == str(REPO_ROOT / "models" / "h3")


def test_explicit_empty_model_key_stays_not_configured(monkeypatch, tmp_path):
    """KEY= in an existing .env keeps its old meaning (not configured); only an absent key gets the clone default."""
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)
    env = tmp_path / "old.env"
    env.write_text("H3_MODEL_DIR=\nFLUX_LORA_ROOT=\nSTORAGE_BASE_PATH=\n")
    s = Settings(_env_file=str(env))
    assert s.H3_MODEL_DIR == ""
    assert s.FLUX_LORA_ROOT == ""
    assert s.STORAGE_BASE_PATH == str(REPO_ROOT / "storage")   # always had a default
    assert s.IMAGE_MODEL_ROOT == str(REPO_ROOT / "models" / "image")   # absent: clone default
    assert resolve_repo_path("/abs/x") == "/abs/x"


# --- import quantization Python -------------------------------------------------------------------------------------

def test_import_quant_python_prefers_clone_import_venv(monkeypatch, tmp_path):
    fake_repo = tmp_path / "clone"
    clone_py = fake_repo / ".venvs" / "import" / "bin" / "python"
    legacy_py = tmp_path / "home" / ".venvs" / "aimm-modelopt" / "bin" / "python"
    monkeypatch.setattr(repo_paths, "REPO_ROOT", fake_repo)
    monkeypatch.setattr(repo_paths, "IMPORT_QUANT_PYTHON_CANDIDATES",
                        (".venvs/import/bin/python", str(legacy_py)))
    assert resolve_import_quant_python("") == str(clone_py)          # neither exists: the installer's location
    legacy_py.parent.mkdir(parents=True)
    legacy_py.write_text("")
    assert resolve_import_quant_python("") == str(legacy_py)         # only the old one exists
    clone_py.parent.mkdir(parents=True)
    clone_py.write_text("")
    assert resolve_import_quant_python("") == str(clone_py)          # both exist: the clone's import venv wins
    assert resolve_import_quant_python("/opt/quant/bin/python") == "/opt/quant/bin/python"
    assert resolve_import_quant_python(".venvs/custom/bin/python") == str(fake_repo / ".venvs/custom/bin/python")


def test_import_quant_python_shipped_default_is_empty():
    assert Settings.model_fields["IMPORT_QUANT_PYTHON"].default == ""
    assert repo_paths.IMPORT_QUANT_PYTHON_CANDIDATES == (".venvs/import/bin/python",
                                                         "~/.venvs/aimm-modelopt/bin/python")


# --- installer --------------------------------------------------------------------------------------------------------

@pytest.mark.skipif(not shutil.which("bash"), reason="bash not available")
def test_install_dry_run_creates_and_prints_default_layout(tmp_path):
    fresh = tmp_path / "clone"
    (fresh / "backend").mkdir(parents=True)
    (fresh / "backend" / "main.py").write_text("")
    shutil.copy(REPO_ROOT / ".env.example", fresh / ".env.example")
    out = subprocess.run(["bash", str(REPO_ROOT / "scripts" / "install.sh"), "--dry-run", "--root", str(fresh)],
                         capture_output=True, text=True, cwd=tmp_path, timeout=60)
    assert out.returncode == 0, out.stderr
    text = out.stdout
    for rel in ("models/h3", "models/h3-converted", "models/image", "models/audio", "models/upscalers/RelayVSR_X2",
                "models/flux1-dev", "models/loras/flux", "storage", "storage/library", "storage/library/models",
                "storage/library/loras", "storage/import_staging"):
        assert f"+ mkdir -p {fresh}/{rel}\n" in text, rel
        assert f"<clone>/{rel} " in text, rel
    assert "Default layout" in text
    assert not (fresh / "models").exists()   # a dry run only prints


@pytest.mark.skipif(not shutil.which("bash"), reason="bash not available")
def test_install_layout_follows_env_overrides(tmp_path):
    fresh = tmp_path / "clone"
    (fresh / "backend").mkdir(parents=True)
    (fresh / "backend" / "main.py").write_text("")
    (fresh / ".env").write_text("STORAGE_BASE_PATH=/srv/aimm/storage\nH3_MODEL_DIR=./weights/../h3-src\n")
    out = subprocess.run(["bash", str(REPO_ROOT / "scripts" / "install.sh"), "--dry-run", "--root", str(fresh)],
                         capture_output=True, text=True, cwd=tmp_path, timeout=60)
    assert out.returncode == 0, out.stderr
    text = out.stdout
    assert f"+ mkdir -p {fresh}/h3-src\n" in text
    assert "+ mkdir -p /srv/aimm" not in text                       # outside the clone: not created
    assert "STORAGE_BASE_PATH is outside the clone (/srv/aimm/storage)" in text
    assert "/srv/aimm/storage/library" in text                       # library default follows the storage override


def test_imported_loras_and_models_are_siblings_in_default_library(clean_env, monkeypatch):
    """Imported models -> storage/library/models/<id>, imported LoRAs -> storage/library/loras/<id>."""

    from backend.importer import library_dir

    s = Settings(**clean_env)
    monkeypatch.setattr("backend.importer.get_settings", lambda: s)
    lib = library_dir()
    source = (REPO_ROOT / "backend" / "importer" / "pipeline.py").read_text()
    assert 'library_dir() / "loras" / imp.id' in source
    assert 'library_dir() / "models" / imp.id' in source
    assert lib / "loras" == REPO_ROOT / "storage" / "library" / "loras"
    assert lib / "models" == REPO_ROOT / "storage" / "library" / "models"
    assert (lib / "loras").parent == (lib / "models").parent
