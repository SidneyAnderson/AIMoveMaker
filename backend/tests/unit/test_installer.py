"""INSTALL-02 to INSTALL-04 (v1.4) and v1.5 B7: the installer and start script stay native (no Docker, no Windows)."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.skipif(not shutil.which("bash"), reason="bash not available")
def test_install_dry_run_starts_native_redis_and_engine_venvs(tmp_path):
    out = subprocess.run(["bash", str(ROOT / "scripts" / "install.sh"), "--dry-run"], capture_output=True, text=True,
                         cwd=ROOT, timeout=60)
    assert out.returncode == 0, out.stderr
    text = out.stdout
    # Redis is installed natively and then started, or reported as already running
    assert "apt-get install -y -qq redis-server" in text
    assert any(line in text for line in ("systemctl enable --now redis-server", "service redis-server start",
                                         "Redis: running"))
    for venv in (".venvs/h3", ".venvs/audio", ".venvs/import", ".venvs/upscale"):
        assert f"{venv}/bin/pip install -q -r" in text
    # RelayVSR runner (v1.5 B11): LightX2V from source at a pinned commit, never a ComfyUI install
    assert ".vendor/LightX2V checkout --quiet 0e5e721e1242f3bfb4a29a5ee842353fd3ebfa62" in text
    assert "pip install -q --no-deps -e" in text and "comfyui" not in text.lower()
    # SAM 3 comes from source at a pinned commit into the audio venv; its packages are pinned in audio.txt
    assert ".vendor/sam3 checkout --quiet 31cb7e624e4fe95301b1be1d4e809111593d2e45" in text
    assert ".venvs/audio/bin/pip install -q --no-deps -e" in text
    audio_reqs = (ROOT / "requirements" / "audio.txt").read_text()
    for pin in ("iopath==", "timm==", "ftfy==6.1.1"):
        assert pin in audio_reqs, pin
    skipped = subprocess.run(["bash", str(ROOT / "scripts" / "install.sh"), "--dry-run", "--skip-upscaler"],
                             capture_output=True, text=True, cwd=ROOT, timeout=60).stdout
    assert ".venvs/upscale" not in skipped and ".venvs/h3/bin/pip" in skipped
    assert "alembic upgrade head" in text and "backend.seed" in text and "chmod 600 .env" in text
    # Redis stays on the release line the spec names: the official source also carries Redis 8, so apt is pinned
    assert "Pin: version 6:7.4.*" in text and "--force-confold" in text
    only = subprocess.run(["bash", str(ROOT / "scripts" / "install.sh"), "--dry-run", "--redis-only"],
                          capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert only.returncode == 0, only.stderr
    assert "apt-get install -y -qq redis-server" in only.stdout and "Redis only, done" in only.stdout
    for other in ("ffmpeg", ".venvs/", "alembic", "backend.seed", "npm", "chmod 600 .env"):
        assert other not in only.stdout, other   # nothing but Redis is touched
    line8 = subprocess.run(["bash", str(ROOT / "scripts" / "install.sh"), "--dry-run", "--redis-only"],
                           capture_output=True, text=True, cwd=ROOT, timeout=60,
                           env={**__import__("os").environ, "REDIS_SERIES": "8.12"}).stdout
    assert "Pin: version 6:8.12.*" in line8
    # INSTALL-03: with --env-root the environments are created on that folder and linked into the install root
    # Run against an empty stand-in root, so the result does not depend on whether this checkout is itself installed.
    fresh = tmp_path / "root"
    (fresh / "backend").mkdir(parents=True)
    (fresh / "backend" / "main.py").write_text("")
    linked = subprocess.run(["bash", str(ROOT / "scripts" / "install.sh"), "--dry-run", "--root", str(fresh),
                             "--env-root", "/tmp/aimm-env-x"],
                            capture_output=True, text=True, cwd=ROOT, timeout=60).stdout
    for name in ("venv", ".venvs", ".vendor"):
        assert f"ln -s /tmp/aimm-env-x/{name} " in linked, name
    assert "-m venv /tmp/aimm-env-x/venv" in linked and "-m venv /tmp/aimm-env-x/.venvs/h3" in linked
    plain = subprocess.run(["bash", str(ROOT / "scripts" / "install.sh"), "--dry-run", "--root", str(fresh)],
                           capture_output=True, text=True, cwd=ROOT, timeout=60).stdout
    assert "ln -s" not in plain and f"-m venv {fresh}/venv" in plain   # without the option nothing is linked


def test_no_docker_memurai_or_windows_installer():
    for rel in ("scripts/install.sh", "start.sh", "setup.sh"):
        code = "\n".join(line for line in (ROOT / rel).read_text().lower().splitlines()
                         if not line.lstrip().startswith("#"))  # comments may say what is not used
        assert "docker" not in code.replace("docker is not used", "") and "memurai" not in code, rel
    assert not (ROOT / "scripts" / "install.ps1").exists()
    for rel in ("requirements/h3.txt", "requirements/audio.txt", "requirements/import.txt",
                "requirements/upscale.txt"):
        assert (ROOT / rel).exists()
    # The upscaler is a subprocess with its own pins (LightX2V wants redis 6.4.0): it must not pull the app stack in
    assert "-r base.txt" not in (ROOT / "requirements/upscale.txt").read_text()
    # The app venv pins the measured PyTorch build: requirements.txt alone lets pip pull the newest one as a
    # dependency, and the first clean install got a build that aborted on the first CUDA query.
    app = (ROOT / "requirements/app.txt").read_text()
    assert "-r ../requirements.txt" in app and "torch==2.11.0+cu128" in app and "torchvision==0.26.0+cu128" in app
    assert 'requirements/app.txt' in (ROOT / "scripts/install.sh").read_text()
    assert "diffusers==0.43.0" in (ROOT / "requirements/h3.txt").read_text()
    # The engine venvs must not include the v1 requirements.txt: its diffusers 0.33 / transformers 4.46 pins conflict
    # with the pinned GPU stacks (found before the first real install, December 2, 2026).
    base = [line.split("==")[0].split("[")[0].strip().lower()
            for line in (ROOT / "requirements/base.txt").read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")]
    assert base and not {"diffusers", "transformers", "torch", "numpy"} & set(base)
    for rel in ("requirements/h3.txt", "requirements/audio.txt"):
        body = (ROOT / rel).read_text()
        assert "-r base.txt" in body and "../requirements.txt" not in body, rel
