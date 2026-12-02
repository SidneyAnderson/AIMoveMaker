"""Conversion and quantization steps of Import Model (v1.4 IMPORT-06 to IMPORT-09; v1.5 B5-02).

- ComfyUI `int8_HQ` / ConvRot sources are rejected: `unsupported_comfy_quant` (IMPORT-09; dequant path is TBD).
- ComfyUI-packed H3 BF16 (fused qkv_proj, pruned AdaLN) needs the AdaLN reconstruction that is still TBD (R2). The
  converter fails closed with `conversion_failed` (IMPORT-06) instead of guessing the formula.
- Standard Diffusers H3 transformers are quantized to NVFP4 with ModelOpt through `phase0/modelopt_convert.py`,
  the measured reference (v1.5 B5-02), run as a subprocess in the quantization venv. AdaLN is quantized and the
  modules H3 keeps in fp32 stay fp32 (handled by that script).
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

from backend.config import get_settings

REPO = Path(__file__).resolve().parents[2]
MODELOPT_SCRIPT = REPO / "phase0" / "modelopt_convert.py"


class ImportStepError(Exception):
    def __init__(self, error_code: str, message: str):
        super().__init__(message)
        self.error_code = error_code
        self.message = message


def check_convertible(detection: dict) -> None:
    layout = detection["layout"]
    if layout == "comfyui_quant":
        raise ImportStepError("unsupported_comfy_quant",
                              "ComfyUI int8_HQ / ConvRot weights cannot be imported. Supply the BF16 source instead.")
    if layout == "comfyui_packed":
        raise ImportStepError("conversion_failed",
                              "ComfyUI-packed H3 checkpoints need the pruned AdaLN expansion, which is not verified "
                              "yet (addendum R2). The import stops here and the original is untouched.")
    if layout == "unknown":
        raise ImportStepError("conversion_failed", "The file's layout was not recognised.")


def component_dir_for(src: str, detection: dict, partition: str, work_dir: Path) -> tuple[Path, str]:
    """(model_dir, subfolder) that modelopt_convert.py can load. A single standard file gets a temporary component
    folder holding the file (linked, not copied) and the matching H3 config."""
    p = Path(src)
    if detection.get("is_dir"):
        return p.parent, p.name
    subfolder = "transformer_ref" if partition == "ref2va" else "transformer"
    h3 = get_settings().H3_MODEL_DIR
    cfg = Path(h3) / subfolder / "config.json"
    if not cfg.exists():
        raise ImportStepError("conversion_failed", "H3_MODEL_DIR is not set or has no transformer config.")
    comp = work_dir / "model" / subfolder
    comp.mkdir(parents=True, exist_ok=True)
    shutil.copy2(cfg, comp / "config.json")
    link = comp / "diffusion_pytorch_model.safetensors"
    if not link.exists():
        try:
            os.symlink(p, link)
        except OSError:
            shutil.copy2(p, link)
    return comp.parent, subfolder


def quantize_nvfp4(model_dir: Path, subfolder: str, out_dir: Path, timeout_s: int = 6 * 3600) -> dict:
    """Run ModelOpt NVFP4 conversion; returns its manifest. Raises ImportStepError on failure."""
    py = os.path.expanduser(get_settings().IMPORT_QUANT_PYTHON)
    cmd = [py, str(MODELOPT_SCRIPT), "--model-dir", str(model_dir), "--subfolder", subfolder,
           "--cls", "MiniMaxH3Transformer3DModel", "--out", str(out_dir)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, cwd=str(REPO),
                              env={**os.environ, "HF_HUB_OFFLINE": "1", "PYTHONUNBUFFERED": "1"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ImportStepError("quantization_failed", f"Quantization could not run: {type(exc).__name__}")
    manifest = out_dir / "manifest.json"
    if proc.returncode != 0 or not manifest.exists():
        tail = (proc.stderr or proc.stdout or "")[-600:]
        raise ImportStepError("quantization_failed", f"ModelOpt conversion failed: {tail}")
    return json.loads(manifest.read_text())
