"""Installer foundation-model downloads (owner request, December 8, 2026). Dry runs only: nothing is downloaded."""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# The download CLI is `hf` (huggingface_hub >= 1.0) or `huggingface-cli` (older), depending on the machine.
HF = r"(?:hf|huggingface-cli)"

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("download_models", ROOT / "scripts" / "download_models.py")
dm = importlib.util.module_from_spec(_spec)
sys.modules["download_models"] = dm
_spec.loader.exec_module(dm)


@pytest.fixture
def clone(tmp_path, monkeypatch):
    for key in ("H3_MODEL_DIR", "H3_CONVERTED_DIR", "IMAGE_MODEL_ROOT", "AUDIO_MODEL_ROOT", "UPSCALER_MODEL_DIR",
                "FLUX1_DEV_DIR", "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    root = tmp_path / "clone"
    (root / "backend").mkdir(parents=True)
    (root / "backend" / "main.py").write_text("")
    return root


def run_dl(root: Path, *args: str, env: dict | None = None) -> subprocess.CompletedProcess:
    full_env = {k: v for k, v in os.environ.items() if k not in ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN")}
    full_env.update(env or {})
    return subprocess.run([sys.executable, str(ROOT / "scripts" / "download_models.py"), "--root", str(root), *args],
                          capture_output=True, text=True, timeout=60, env=full_env, cwd=root.parent)


def test_catalog_matches_registry_packs():
    from backend.audio_registry import AUDIO_TOOL_PACK
    from backend.image_registry import IMAGE_MODEL_PACK

    catalog = {m.repo for m in dm.MODELS}
    for spec in IMAGE_MODEL_PACK:
        assert spec["hf_repo_id"] in catalog, spec["machine_key"]
    for spec in AUDIO_TOOL_PACK:
        assert spec["hf_repo_id"] in catalog, spec["machine_key"]
    assert "MiniMaxAI/MiniMax-H3" in catalog
    # Pack folder names are the download subfolders.
    by_repo = {m.repo: m for m in dm.MODELS}
    for spec in IMAGE_MODEL_PACK:
        if spec.get("local") == "flux":
            assert by_repo[spec["hf_repo_id"]].setting == "FLUX1_DEV_DIR"
        else:
            assert by_repo[spec["hf_repo_id"]].subdir == spec["folder"], spec["machine_key"]
    for spec in AUDIO_TOOL_PACK:
        if spec["folder"]:
            assert by_repo[spec["hf_repo_id"]].subdir == spec["folder"], spec["machine_key"]


def test_dry_run_lists_planned_downloads_in_default_folders(clone):
    out = run_dl(clone, "--dry-run")
    assert out.returncode == 0, out.stderr
    text = out.stdout
    expected = {
        "MiniMaxAI/MiniMax-H3": "models/h3",
        "Tongyi-MAI/Z-Image-Turbo": "models/image/Z-Image-Turbo",
        "MiniMaxAI/MiniMax-H3-Image": "models/image/MiniMax-H3-Image",
        "openai/whisper-large-v3-turbo": "models/audio/whisper-large-v3-turbo",
        "hexgrad/Kokoro-82M": "models/audio/Kokoro-82M",
        "lightx2v/RelayVSR_X2": "models/upscalers/RelayVSR_X2",
    }
    for repo, rel in expected.items():
        assert re.search(rf"\+ {HF} download {re.escape(repo)} --local-dir {re.escape(str(clone))}/{rel} ", text), repo
    assert "Total still to download" in text
    assert "LoRAs are not downloaded" in text
    assert not (clone / "models").exists()          # dry run writes nothing


def test_dry_run_uses_absolute_env_overrides(clone):
    other = clone.parent / "disk"
    (clone / ".env").write_text(f"AUDIO_MODEL_ROOT={other}/audio\nH3_MODEL_DIR=weights/h3\n")
    out = run_dl(clone, "--dry-run", "--models", "whisper,h3")
    assert out.returncode == 0, out.stderr
    assert f"--local-dir {other}/audio/whisper-large-v3-turbo " in out.stdout
    assert f"--local-dir {clone}/weights/h3 " in out.stdout


def test_models_option_none_and_unknown(clone):
    out = run_dl(clone, "--dry-run", "--models", "none")
    assert out.returncode == 0 and "No models selected" in out.stdout
    bad = run_dl(clone, "--dry-run", "--models", "nope")
    assert bad.returncode != 0 and "Unknown model 'nope'" in (bad.stderr + bad.stdout)


def test_gated_models_skipped_without_token(clone):
    out = run_dl(clone, "--dry-run", "--models", "flux1-dev,klein,sam3.1,whisper")
    text = out.stdout
    for key, repo in (("flux1-dev", "black-forest-labs/FLUX.1-dev"), ("klein", "black-forest-labs/flux-3-image-klein"),
                      ("sam3.1", "facebook/sam3.1")):
        assert f"SKIP {key}: {repo} is gated and HF_TOKEN is not set" in text
        assert f"https://huggingface.co/{repo}" in text
        assert not re.search(rf"\+ {HF} download {repo} ", text)
    assert re.search(rf"\+ {HF} download openai/whisper-large-v3-turbo ", text)


def test_gated_models_planned_with_token_and_token_not_printed(clone):
    secret = "hf_fake_token_for_test_only"
    out = run_dl(clone, "--dry-run", "--models", "flux1-dev", env={"HF_TOKEN": secret})
    assert re.search(rf"\+ {HF} download black-forest-labs/FLUX.1-dev ", out.stdout)
    assert "--token" not in out.stdout
    assert secret not in out.stdout and secret not in out.stderr


def test_complete_model_is_skipped(clone):
    target = clone / "models" / "audio" / "whisper-large-v3-turbo"
    target.mkdir(parents=True)
    (target / "config.json").write_text("{}")
    (target / "model.safetensors").write_text("x")
    (target / dm.COMPLETE_MARKER).write_text("{}")
    out = run_dl(clone, "--dry-run", "--models", "whisper")
    assert "complete" in out.stdout
    assert not re.search(rf"\+ {HF} download openai/whisper-large-v3-turbo", out.stdout)


def test_h3_conversion_planned_with_opt_out(clone):
    (clone / "models" / "h3" / "transformer").mkdir(parents=True)
    (clone / "models" / "h3" / "transformer" / "config.json").write_text("{}")
    out = run_dl(clone, "--dry-run", "--models", "h3")
    assert "+ " in out.stdout and "phase0/modelopt_convert.py --model-dir" in out.stdout
    assert "--subfolder transformer --cls MiniMaxH3Transformer3DModel" in out.stdout
    assert "models/h3-converted/transformer-modelopt-nvfp4" in out.stdout
    assert "RAM" in out.stdout
    skipped = run_dl(clone, "--dry-run", "--models", "h3", "--skip-h3-convert")
    assert "phase0/modelopt_convert.py" not in skipped.stdout


@pytest.mark.skipif(not shutil.which("bash"), reason="bash not available")
def test_install_dry_run_model_options(clone):
    shutil.copy(ROOT / ".env.example", clone / ".env.example")
    base = ["bash", str(ROOT / "scripts" / "install.sh"), "--dry-run", "--root", str(clone)]
    out = subprocess.run(base, capture_output=True, text=True, timeout=60).stdout
    assert "Foundation models" in out and re.search(rf"\+ {HF} download MiniMaxAI/MiniMax-H3 ", out)
    assert out.index("Foundation models") < out.index("Seeding the bootstrap Admin")   # download before the seed
    none = subprocess.run([*base, "--skip-models"], capture_output=True, text=True, timeout=60).stdout
    assert "Model downloads skipped" in none and not re.search(rf"\+ {HF} download", none)
    some = subprocess.run([*base, "--models", "kokoro"], capture_output=True, text=True, timeout=60).stdout
    assert re.search(rf"\+ {HF} download hexgrad/Kokoro-82M ", some) and "MiniMaxAI/MiniMax-H3 --local-dir" not in some


def test_h3_image_transformer_is_converted_after_its_download(clone):
    # Not downloaded yet: the convert step says so instead of failing.
    out = run_dl(clone, "--dry-run", "--models", "h3-image")
    assert out.returncode == 0, out.stderr
    assert "image_transformer-modelopt-nvfp4: skipped" in out.stdout
    src = clone / "models" / "image" / "MiniMax-H3-Image" / "transformer_diffusers"
    src.mkdir(parents=True)
    (src / "config.json").write_text("{}")
    out = run_dl(clone, "--dry-run", "--models", "h3-image")
    assert re.search(r"modelopt_convert\.py --model-dir \S+/models/image/MiniMax-H3-Image --subfolder "
                     r"transformer_diffusers --cls MiniMaxH3ImageTransformer2DModel --out "
                     r"\S+/models/h3-converted/image_transformer-modelopt-nvfp4", out.stdout), out.stdout
    assert "modelopt_convert.py" not in run_dl(clone, "--dry-run", "--models", "h3-image", "--skip-h3-convert").stdout


def test_converter_quantizes_the_h3_image_adaln_like_the_video_transformer():
    spec = importlib.util.spec_from_file_location("modelopt_convert", ROOT / "phase0" / "modelopt_convert.py")
    conv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conv)
    assert conv.QUANTIZE_ANYWAY["MiniMaxH3ImageTransformer2DModel"] == conv.QUANTIZE_ANYWAY["MiniMaxH3Transformer3DModel"]
