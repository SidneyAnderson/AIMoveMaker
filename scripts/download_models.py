#!/usr/bin/env python3
"""Download the foundation models into the configured folders (default: inside the clone).

Owner request, December 8, 2026. Run by scripts/install.sh, or on its own:

    python3 scripts/download_models.py [--models all|none|a,b,...] [--dry-run] [--skip-h3-convert]

- Every repo id below is one the registry packs name (backend/h3_registry.py, backend/image_registry.py,
  backend/audio_registry.py) and was checked on huggingface.co on December 8, 2026.
- LoRAs are never downloaded; the user supplies them after install.
- Downloads use `hf download` (huggingface_hub >= 1.0) or `huggingface-cli download` (older), which resume partial
  files. A model whose files are all present is skipped.
- Free disk space is checked against the total still to download before anything is fetched.
- Gated repos: HF_TOKEN (or HUGGING_FACE_HUB_TOKEN) from the environment only; never printed or put on a command
  line. Without a token, or without access, the model is skipped with a message naming the page to accept.
- H3: the registry runs the transformer and text encoder from ModelOpt NVFP4 checkpoints in H3_CONVERTED_DIR. After
  the H3 download the "quality" bases (FL2VA, Ref2VA) and the text encoder are converted with
  phase0/modelopt_convert.py in the import venv. The turbo4/turbo8 bases need MiniMax's turbo LoRAs merged before
  quantizing; those are LoRAs, so they are not downloaded and those bases are not converted here.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GB = 1_000_000_000
DISK_MARGIN = 1.05          # keep 5 % headroom over the bytes still to download
COMPLETE_MARKER = ".aimm-download-complete.json"

# Junk never needed by the app.
_JUNK = ("assets/*", "docs/*", "images/*", "examples/*", "samples/*", "eval/*", "*.jpg", "*.png", "*.gif", "*.mp4",
         "*.webp", ".gitattributes")


@dataclass
class Model:
    key: str                      # name used in --models
    repo: str                     # Hugging Face repo id
    setting: str                  # .env key that holds the root folder
    default_rel: str              # default folder relative to the clone when the key is unset
    subdir: str = ""              # folder under the root (packs put each model in its own folder)
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = _JUNK
    gated: str = "no"             # no | auto | manual (from the HF API, December 8, 2026)
    size_bytes: int = 0           # planned download size, measured from the HF API on December 8, 2026
    what: str = ""
    sentinels: tuple[str, ...] = field(default_factory=tuple)   # files that must exist for "complete"


# The H3 Diffusers layout at the top of MiniMaxAI/MiniMax-H3. FL2VA/ and Ref2VA/ (144 GB each, native format) are left
# out. The bf16 transformer / transformer_ref / text_encoder weights are kept: the NVFP4 conversion reads them.
_H3_INCLUDE = ("model_index.json", "modular_model_index.json", "scheduler/*", "audio_scheduler/*", "tokenizer/*",
               "processor/*", "vae/*", "audio_vae/*", "text_encoder/*", "transformer/*", "transformer_ref/*")
# H3-Image's modular index points at transformer_diffusers/ and vae_diffusers/; transformer/ and vae/ are duplicates.
_H3_IMAGE_INCLUDE = ("model_index.json", "modular_model_index.json", "pdd_*", "scheduler/*", "tokenizer/*",
                     "processor/*", "text_encoder/*", "transformer_diffusers/*", "vae_diffusers/*")

MODELS: tuple[Model, ...] = (
    Model("h3", "MiniMaxAI/MiniMax-H3", "H3_MODEL_DIR", "models/h3", include=_H3_INCLUDE, gated="no",
          size_bytes=210_330_000_000, what="MiniMax H3 Diffusers repo (bf16 transformers, text encoder, VAEs)",
          sentinels=("model_index.json", "transformer/config.json", "transformer_ref/config.json",
                     "text_encoder/config.json", "vae/config.json", "audio_vae/config.json")),
    Model("z-image-turbo", "Tongyi-MAI/Z-Image-Turbo", "IMAGE_MODEL_ROOT", "models/image", "Z-Image-Turbo",
          gated="no", size_bytes=32_850_000_000, what="Z-Image-Turbo (text-to-image default)",
          sentinels=("model_index.json",)),
    Model("klein", "black-forest-labs/flux-3-image-klein", "IMAGE_MODEL_ROOT", "models/image", "flux-3-image-klein",
          exclude=_JUNK + ("variants/*", "model.safetensors", "ae.safetensors"), gated="auto",
          size_bytes=20_320_000_000, what="FLUX 3 Image Klein (edit default)", sentinels=("modular_model_index.json",)),
    Model("klein-base", "black-forest-labs/flux-3-image-klein-base", "IMAGE_MODEL_ROOT", "models/image",
          "flux-3-image-klein-base", exclude=_JUNK + ("variants/*", "model.safetensors", "ae.safetensors"),
          gated="auto", size_bytes=20_300_000_000, what="FLUX 3 Image Klein base (LoRA training base)",
          sentinels=("modular_model_index.json",)),
    Model("krea-2-turbo", "krea/Krea-2-Turbo", "IMAGE_MODEL_ROOT", "models/image", "Krea-2-Turbo",
          exclude=_JUNK + ("turbo.safetensors",), gated="auto", size_bytes=35_680_000_000,
          what="Krea 2 Turbo (optional text-to-image)", sentinels=("model_index.json",)),
    Model("krea-2-raw", "krea/Krea-2-Raw", "IMAGE_MODEL_ROOT", "models/image", "Krea-2-Raw",
          exclude=_JUNK + ("raw.safetensors",), gated="auto", size_bytes=35_680_000_000,
          what="Krea 2 Raw (LoRA training base)", sentinels=("model_index.json",)),
    Model("h3-image", "MiniMaxAI/MiniMax-H3-Image", "IMAGE_MODEL_ROOT", "models/image", "MiniMax-H3-Image",
          include=_H3_IMAGE_INCLUDE, gated="no", size_bytes=135_390_000_000, what="MiniMax-H3-Image",
          sentinels=("modular_model_index.json",)),
    Model("h3-image-pe", "MiniMaxAI/MiniMax-H3-Image-PE", "IMAGE_MODEL_ROOT", "models/image", "MiniMax-H3-Image-PE",
          gated="no", size_bytes=17_940_000_000, what="MiniMax-H3-Image-PE (prompt expander for H3-Image stills)",
          sentinels=("model.safetensors.index.json", "hf_quant_config.json", "prompt/t2i/request_params.json")),
    Model("flux1-dev", "black-forest-labs/FLUX.1-dev", "FLUX1_DEV_DIR", "models/flux1-dev",
          exclude=_JUNK + ("flux1-dev.safetensors", "ae.safetensors"), gated="auto", size_bytes=33_740_000_000,
          what="FLUX.1 Dev Diffusers layout (character stills with a FLUX LoRA)", sentinels=("model_index.json",)),
    Model("whisper", "openai/whisper-large-v3-turbo", "AUDIO_MODEL_ROOT", "models/audio", "whisper-large-v3-turbo",
          gated="no", size_bytes=1_620_000_000, what="Whisper large-v3 turbo (speech to text)",
          sentinels=("config.json",)),
    Model("qwen3-asr", "Qwen/Qwen3-ASR-1.7B", "AUDIO_MODEL_ROOT", "models/audio", "Qwen3-ASR-1.7B",
          gated="no", size_bytes=4_700_000_000, what="Qwen3-ASR 1.7B (speech to text)", sentinels=("config.json",)),
    Model("forced-aligner", "Qwen/Qwen3-ForcedAligner-0.6B", "AUDIO_MODEL_ROOT", "models/audio",
          "Qwen3-ForcedAligner-0.6B", gated="no", size_bytes=1_840_000_000, what="Qwen3 ForcedAligner (word timing)",
          sentinels=("config.json",)),
    Model("voxcpm2", "openbmb/VoxCPM2", "AUDIO_MODEL_ROOT", "models/audio", "VoxCPM2",
          gated="no", size_bytes=4_960_000_000, what="VoxCPM2 (narration and voice cloning)",
          sentinels=("config.json",)),
    Model("kokoro", "hexgrad/Kokoro-82M", "AUDIO_MODEL_ROOT", "models/audio", "Kokoro-82M",
          exclude=("assets/*", "samples/*", "eval/*", "*.jpg", "*.png", ".gitattributes"),
          gated="no", size_bytes=360_000_000, what="Kokoro-82M (narration, preset voices)",
          sentinels=("kokoro-v1_0.pth",)),
    Model("sam3.1", "facebook/sam3.1", "AUDIO_MODEL_ROOT", "models/audio", "sam3.1",
          gated="manual", size_bytes=3_510_000_000, what="SAM 3.1 (masks)", sentinels=("config.json",)),
    Model("relayvsr", "lightx2v/RelayVSR_X2", "UPSCALER_MODEL_DIR", "models/upscalers/RelayVSR_X2",
          include=("wan_x2.safetensors", "flash_x2.safetensors"), gated="no", size_bytes=10_260_000_000,
          what="RelayVSR X2 (video upscaler)", sentinels=("wan_x2.safetensors", "flash_x2.safetensors")),
)
BY_KEY = {m.key: m for m in MODELS}

# H3 NVFP4 conversions (quality base only; turbo variants need the turbo LoRAs, which are not downloaded).
H3_CONVERSIONS = (
    # (subfolder, class, output folder under H3_CONVERTED_DIR)
    ("transformer", "MiniMaxH3Transformer3DModel", "transformer-modelopt-nvfp4"),
    ("transformer_ref", "MiniMaxH3Transformer3DModel", "transformer_ref-modelopt-nvfp4"),
    ("text_encoder", "Qwen3VLForConditionalGeneration", "text_encoder-modelopt-nvfp4"),
)


def read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


def resolve_setting(key: str, default_rel: str, env_file: dict[str, str], root: Path) -> tuple[str, str]:
    """(absolute folder, source). Same rules as backend/repo_paths.py: absolute kept, relative against the clone,
    unset -> default. An explicit empty value falls back to the default here, because a download needs a folder."""
    raw = os.environ.get(key, env_file.get(key))
    if raw is None or not raw.strip():
        return str(root / default_rel), "default"
    value = os.path.expanduser(raw.strip())
    if os.path.isabs(value):
        return value, ".env"
    return os.path.normpath(os.path.join(str(root), value)), ".env"


def target_dir(model: Model, env_file: dict[str, str], root: Path) -> tuple[Path, str]:
    base, source = resolve_setting(model.setting, model.default_rel, env_file, root)
    return (Path(base) / model.subdir if model.subdir else Path(base)), source


def select_models(spec: str) -> list[Model]:
    spec = (spec or "all").strip()
    if spec == "all":
        return list(MODELS)
    if spec == "none":
        return []
    chosen = []
    for key in [k.strip() for k in spec.split(",") if k.strip()]:
        if key not in BY_KEY:
            raise SystemExit(f"Unknown model '{key}'. Known: {', '.join(BY_KEY)}")
        chosen.append(BY_KEY[key])
    return chosen


def hf_token() -> str | None:
    return os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN") or None


def hf_access(repo: str, token: str | None) -> str:
    """'ok', 'gated' (401/403) or 'unknown' (network error). Reads the repo metadata only."""
    req = urllib.request.Request(f"https://huggingface.co/api/models/{repo}")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return "ok" if resp.status == 200 else "unknown"
    except urllib.error.HTTPError as exc:
        return "gated" if exc.code in (401, 403) else "unknown"
    except (urllib.error.URLError, OSError):
        return "unknown"


def is_complete(model: Model, target: Path) -> bool:
    if not all((target / s).exists() for s in model.sentinels):
        return False
    marker = target / COMPLETE_MARKER
    if marker.exists():
        return True
    # No marker (for example weights placed by hand): complete when no partial downloads remain and weights exist.
    if any(target.rglob("*.incomplete")):
        return False
    return any(p.suffix in (".safetensors", ".pth", ".pt", ".bin") for p in target.rglob("*") if p.is_file())


def download_cli(root: Path) -> list[str] | None:
    for cand in (root / ".venvs" / "import" / "bin" / "hf", root / ".venvs" / "h3" / "bin" / "hf",
                 root / "venv" / "bin" / "hf"):
        if cand.exists():
            return [str(cand), "download"]
    found = shutil.which("hf")
    if found:
        return [found, "download"]
    for cand in (root / ".venvs" / "import" / "bin" / "huggingface-cli", root / "venv" / "bin" / "huggingface-cli"):
        if cand.exists():
            return [str(cand), "download"]
    found = shutil.which("huggingface-cli")
    return [found, "download"] if found else None


def display_cli(cli: list[str] | None) -> list[str]:
    if not cli:
        return ["hf", "download"]
    return [Path(cli[0]).name, *cli[1:]]


def download_command(cli: list[str], model: Model, target: Path) -> list[str]:
    # Each pattern gets its own flag: with several values after one --include the CLI reads the rest as file names
    # (see backend/tasks/vastai_tasks.py, third live run, December 2, 2026).
    cmd = [*cli, model.repo, "--local-dir", str(target)]
    for pattern in model.include:
        cmd += ["--include", pattern]
    for pattern in model.exclude:
        cmd += ["--exclude", pattern]
    return cmd


def existing_ancestor(path: Path) -> Path:
    p = path
    while not p.exists() and p != p.parent:
        p = p.parent
    return p


def fmt_gb(n: int) -> str:
    return f"{n / GB:,.1f} GB"


def plan(models: list[Model], env_file: dict[str, str], root: Path) -> list[dict]:
    rows = []
    for m in models:
        target, source = target_dir(m, env_file, root)
        rows.append({"model": m, "target": target, "source": source, "complete": is_complete(m, target)})
    return rows


def print_table(rows: list[dict], root: Path) -> None:
    print(f"  {'MODEL':<16} {'HF REPO':<42} {'SIZE':>10} {'GATED':<7} {'STATUS':<10} TARGET")
    for r in rows:
        m = r["model"]
        shown = str(r["target"])
        if shown.startswith(str(root) + "/"):
            shown = "<clone>/" + shown[len(str(root)) + 1:]
        status = "complete" if r["complete"] else "download"
        print(f"  {m.key:<16} {m.repo:<42} {fmt_gb(m.size_bytes):>10} {m.gated:<7} {status:<10} {shown}")


def free_space_ok(rows: list[dict]) -> bool:
    need: dict[Path, int] = {}
    for r in rows:
        if r["complete"]:
            continue
        anchor = existing_ancestor(r["target"])
        need[anchor] = need.get(anchor, 0) + r["model"].size_bytes
    ok = True
    # Group by filesystem device.
    by_dev: dict[int, list[Path]] = {}
    for anchor in need:
        by_dev.setdefault(os.stat(anchor).st_dev, []).append(anchor)
    for anchors in by_dev.values():
        total = sum(need[a] for a in anchors)
        free = shutil.disk_usage(anchors[0]).free
        print(f"  Disk {anchors[0]}: free {fmt_gb(free)}, still to download {fmt_gb(total)}")
        if free < total * DISK_MARGIN:
            ok = False
    return ok


def run_download(cli: list[str], model: Model, target: Path) -> bool:
    target.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    proc = subprocess.run(download_command(cli, model, target), env=env)
    if proc.returncode != 0:
        return False
    (target / COMPLETE_MARKER).write_text(json.dumps({"repo": model.repo}))
    return True


# MiniMax-H3-Image NVFP4 conversion: its 66 GB bf16 transformer, quantized the same way as the H3 video transformer.
# The text encoder is H3's (text_encoder-modelopt-nvfp4 above), so H3-Image needs the H3 download too.
H3_IMAGE_CONVERSION = ("transformer_diffusers", "MiniMaxH3ImageTransformer2DModel", "image_transformer-modelopt-nvfp4")


def h3_image_convert(root: Path, env_file: dict[str, str], dry_run: bool) -> None:
    image_root = Path(resolve_setting("IMAGE_MODEL_ROOT", "models/image", env_file, root)[0])
    src = image_root / "MiniMax-H3-Image"
    conv_dir = Path(resolve_setting("H3_CONVERTED_DIR", "models/h3-converted", env_file, root)[0])
    py = root / ".venvs" / "import" / "bin" / "python"
    sub, cls, out_name = H3_IMAGE_CONVERSION
    out = conv_dir / out_name
    print("")
    print("MiniMax-H3-Image NVFP4 conversion (transformer) into", out)
    if (out / "modelopt_nvfp4.pth").exists():
        print(f"  {out_name}: already converted")
        return
    if not (src / sub / "config.json").exists():
        print(f"  {out_name}: skipped, {src / sub} is missing (H3-Image not downloaded)")
        return
    cmd = [str(py), str(root / "phase0" / "modelopt_convert.py"), "--model-dir", str(src),
           "--subfolder", sub, "--cls", cls, "--out", str(out)]
    if dry_run:
        print("  + " + " ".join(cmd))
        return
    if not py.exists():
        print(f"  {out_name}: skipped, the import venv is missing ({py})")
        return
    proc = subprocess.run(cmd, cwd=str(root))
    print(f"  {out_name}: {'converted' if proc.returncode == 0 else 'FAILED (see output above)'}")


def h3_convert(root: Path, env_file: dict[str, str], dry_run: bool) -> None:
    h3_dir = Path(resolve_setting("H3_MODEL_DIR", "models/h3", env_file, root)[0])
    conv_dir = Path(resolve_setting("H3_CONVERTED_DIR", "models/h3-converted", env_file, root)[0])
    py = root / ".venvs" / "import" / "bin" / "python"
    print("")
    print("H3 NVFP4 conversion (quality base and text encoder) into", conv_dir)
    print("  RAM: each component is loaded in bf16 on the CPU (about 66 GB of weights each); a machine with less RAM")
    print("  leans on swap. Skip it with --skip-h3-convert.")
    for sub, cls, out_name in H3_CONVERSIONS:
        out = conv_dir / out_name
        if (out / "modelopt_nvfp4.pth").exists():
            print(f"  {out_name}: already converted")
            continue
        if not (h3_dir / sub / "config.json").exists():
            print(f"  {out_name}: skipped, {h3_dir / sub} is missing (H3 not downloaded)")
            continue
        cmd = [str(py), str(root / "phase0" / "modelopt_convert.py"), "--model-dir", str(h3_dir),
               "--subfolder", sub, "--cls", cls, "--out", str(out)]
        if dry_run:
            print("  + " + " ".join(cmd))
            continue
        if not py.exists():
            print(f"  {out_name}: skipped, the import venv is missing ({py})")
            continue
        proc = subprocess.run(cmd, cwd=str(root))
        print(f"  {out_name}: {'converted' if proc.returncode == 0 else 'FAILED (see output above)'}")
    print("  The turbo4/turbo8 bases need MiniMax's turbo LoRAs merged before quantizing. LoRAs are not downloaded;")
    print("  convert those bases later with phase0/modelopt_convert.py --merge-lora once you have them.")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(REPO_ROOT), help="clone root (default: this repository)")
    ap.add_argument("--models", default="all", help="all | none | comma list of: " + ", ".join(BY_KEY))
    ap.add_argument("--dry-run", action="store_true", help="print the plan and commands; download nothing")
    ap.add_argument("--skip-h3-convert", action="store_true", help="do not convert the H3 quality base or the H3-Image transformer to NVFP4")
    ap.add_argument("--ignore-disk-check", action="store_true", help="download even if free space looks too small")
    args = ap.parse_args(argv)

    root = Path(args.root).resolve()
    env_file = read_env_file(root / ".env")
    models = select_models(args.models)
    print("")
    print("Foundation models (LoRAs are not downloaded; add them after install)")
    if not models:
        print("  No models selected (--models none).")
        return 0
    rows = plan(models, env_file, root)
    print_table(rows, root)
    todo = [r for r in rows if not r["complete"]]
    print(f"  Total still to download: {fmt_gb(sum(r['model'].size_bytes for r in todo))}")
    if todo and not free_space_ok(rows) and not args.ignore_disk_check and not args.dry_run:
        print("  Not enough free disk space for the planned downloads. Free space, point the folders at another disk")
        print("  in .env, choose fewer models with --models, or pass --ignore-disk-check.")
        if not args.dry_run:
            return 1
        print("  (dry run: continuing with the listing)")

    token = hf_token()
    cli = download_cli(root)
    skipped: list[str] = []
    failed: list[str] = []
    for r in todo:
        m = r["model"]
        page = f"https://huggingface.co/{m.repo}"
        if m.gated != "no":
            if not token:
                print(f"  SKIP {m.key}: {m.repo} is gated and HF_TOKEN is not set. Accept the license at {page}, "
                      "set HF_TOKEN in the environment, and rerun.")
                skipped.append(m.key)
                continue
            if not args.dry_run and hf_access(m.repo, token) == "gated":
                print(f"  SKIP {m.key}: the HF_TOKEN account has no access to {m.repo}. Accept the license at {page} "
                      "and rerun.")
                skipped.append(m.key)
                continue
        if args.dry_run:
            # Show the CLI by name only, so the listing does not depend on where `hf` happens to be installed.
            print("  + " + " ".join(download_command(display_cli(cli), m, r["target"])))
            continue
        if cli is None:
            print(f"  FAIL {m.key}: neither `hf` nor `huggingface-cli` was found (huggingface_hub).")
            failed.append(m.key)
            continue
        print(f"  Downloading {m.key} ({m.repo}) -> {r['target']}")
        if not run_download(cli, m, r["target"]):
            if m.gated != "no":
                print(f"  SKIP {m.key}: download failed; if {m.repo} is gated, accept the license at {page}.")
                skipped.append(m.key)
            else:
                print(f"  FAIL {m.key}: download failed; rerun to resume.")
                failed.append(m.key)

    if not args.skip_h3_convert and any(r["model"].key == "h3" for r in rows):
        h3_convert(root, env_file, args.dry_run)
    if not args.skip_h3_convert and any(r["model"].key == "h3-image" for r in rows):
        h3_image_convert(root, env_file, args.dry_run)
    print("")
    if skipped:
        print("  Skipped (gated): " + ", ".join(skipped))
    if failed:
        print("  Failed: " + ", ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
