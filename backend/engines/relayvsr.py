"""RelayVSR X2: the registered spatial video upscaler (v1.4 EDIT-05, PREVIEW-05; v1.5 Section B11, owner request December 2, 2026).

RelayVSR (Apache-2.0; `lightx2v/RelayVSR_X2`, the native 2x model its authors recommend for MiniMax-H3 output) runs
through LightX2V's own PyTorch CLI in a separate venv, as a subprocess. No ComfyUI: the ComfyUI repack of these
weights (int8 single files) is not used.

Measured on the RTX 5090, 124 frames, December 2, 2026 (GPU memory of the upscaler process):
| Input | Output | Memory | Processing |
|---|---|---|---|
| 1024x576 | 2048x1152 | about 17.2 GB | 16 s |
| 2048x1152 | 4096x2304 | about 25.8 GB | 19 s |
| 4096x2304 in one piece | 8192x4608 | more than 31 GB: does not fit | none |
| 4096x2304 as 3x3 tiles of 1472x896 | 8192x4608 | about 19.1 GB per tile | about 63 s per tile |
Each pass also pays a model load and warmup (about 45 to 110 s). So a pass runs in one piece up to 2048x1152 input
and in overlapping tiles above that (upscale_tiles.py), and the H3 model must be off the card while it runs.
Each 2x pass sharpens edges; it does not invent texture, and chained passes look progressively smoother.
"""
import json
import os
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from backend.config import get_settings
from backend.engines import media
from backend.engines.upscale_tiles import cut_tile, plan_tiles, stitch
from backend.pipelines.adapters.base import RoutingError

SINGLE_PIECE_MAX = (2048, 1152)   # largest input measured in one piece (25.8 GB)
TILE_MAX = (1536, 896)            # tiles at or under this measured 19.1 GB
MAX_PASSES = 3                    # 8x: 1024x576 to 8192x4608
MAX_OUTPUT = (7680, 4320)

Runner = Callable[[list[str], dict], "subprocess.CompletedProcess"]


@dataclass
class Pass:
    src: tuple[int, int]
    out: tuple[int, int]
    tiles: int


@dataclass
class UpscalePlan:
    passes: list[Pass] = field(default_factory=list)
    final: tuple[int, int] = (0, 0)

    def as_dict(self) -> dict:
        return {"passes": [{"in": f"{p.src[0]}x{p.src[1]}", "out": f"{p.out[0]}x{p.out[1]}", "tiles": p.tiles}
                           for p in self.passes], "final": f"{self.final[0]}x{self.final[1]}"}


def _even(v: float) -> int:
    return max(2, int(round(v / 2)) * 2)


def plan(width: int, height: int, target_h: int | None = None, factor: float | None = None) -> UpscalePlan:
    """How many 2x passes reach the target, which of them need tiles, and the exact final size."""
    if target_h is None:
        target_h = _even(height * (factor or 2.0))
    target_h = min(int(target_h), MAX_OUTPUT[1])
    if target_h <= height:
        raise RoutingError("profile_limit_violation", "The upscale target must be larger than the source.",
                           {"limit": "upscale_target", "source_h": height, "target_h": target_h})
    out = UpscalePlan(final=(_even(width * target_h / height), _even(target_h)))
    w, h = width, height
    while h < target_h:
        if len(out.passes) >= MAX_PASSES:
            raise RoutingError("profile_limit_violation",
                               f"The target needs more than {MAX_PASSES} passes (8x) from a {width}x{height} source.",
                               {"limit": "upscale_passes", "max": MAX_PASSES})
        tiles = 1 if (w <= SINGLE_PIECE_MAX[0] and h <= SINGLE_PIECE_MAX[1]) else len(
            plan_tiles(w, h, TILE_MAX[0], TILE_MAX[1]))
        out.passes.append(Pass((w, h), (w * 2, h * 2), tiles))
        w, h = w * 2, h * 2
    return out


_REPO = Path(__file__).resolve().parents[2]


def lightx2v_dir() -> Path | None:
    """LIGHTX2V_DIR, or the installer's clone, or the developer clone: the first that holds lightx2v/infer.py."""
    s = get_settings()
    cands = [Path(s.LIGHTX2V_DIR).expanduser()] if s.LIGHTX2V_DIR else [
        _REPO / ".vendor" / "LightX2V", Path("~/src/LightX2V").expanduser()]
    return next((c for c in cands if (c / "lightx2v" / "infer.py").exists()), None)


def upscaler_python() -> Path | None:
    s = get_settings()
    cands = [Path(os.path.expanduser(s.UPSCALER_PYTHON))] if s.UPSCALER_PYTHON else [
        _REPO / ".venvs" / "upscale" / "bin" / "python", Path("~/.venvs/aimm-upscale/bin/python").expanduser()]
    return next((c for c in cands if c.exists()), None)


def unavailable_reason() -> str | None:
    """None when RelayVSR can run here; otherwise what is missing (nothing is installed or downloaded by the app)."""
    s = get_settings()
    model = Path(s.UPSCALER_MODEL_DIR) if s.UPSCALER_MODEL_DIR else None
    if model is None or not (model / "wan_x2.safetensors").exists() or not (model / "flash_x2.safetensors").exists():
        return "RelayVSR X2 weights (wan_x2.safetensors, flash_x2.safetensors) are not in UPSCALER_MODEL_DIR"
    if lightx2v_dir() is None:
        return "the LightX2V source is not installed (LIGHTX2V_DIR, or run scripts/install.sh)"
    if upscaler_python() is None:
        return "the upscaler Python environment does not exist (UPSCALER_PYTHON, or run scripts/install.sh)"
    return None


def _config(work: Path, offload: bool) -> str:
    cfg = {"native_scale": 2, "attention_backend": "triton", "cross_attention_backend": "torch_sdpa",
           "cpu_offload": offload, "clip_len": 16, "video_codec": "libx265", "video_crf": 12,
           "ffmpeg_preset": "ultrafast", "encoder_threads": 16, "queue_size": 16, "use_compile": True, "warmup": True}
    if offload:
        cfg["offload_granularity"] = "block"
    path = work / "relayvsr_x2.json"
    path.write_text(json.dumps(cfg))
    return str(path)


def run_pass(src: str, out: str, work: Path, runner: Runner) -> None:
    """One LightX2V RelayVSR X2 run (2x)."""
    s = get_settings()
    lx = str(lightx2v_dir() or _REPO / ".vendor" / "LightX2V")
    env = {**os.environ, "PYTHONPATH": lx, "TOKENIZERS_PARALLELISM": "false", "DTYPE": "BF16",
           "SENSITIVE_LAYER_DTYPE": "None", "PROFILING_DEBUG_LEVEL": "0",
           "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True", "PYTORCH_ALLOC_CONF": "expandable_segments:True",
           "MOONCAKE_CONFIG_PATH": f"{lx}/configs/mooncake/mooncake_config.json"}
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    args = [str(upscaler_python() or "python"), "-m", "lightx2v.infer", "--model_cls", "relayvsr_x2", "--task", "sr",
            "--model_path", s.UPSCALER_MODEL_DIR, "--config_json", _config(work, s.UPSCALER_BLOCK_OFFLOAD),
            "--video_path", src, "--sr_ratio", "2", "--save_result_path", out, "--seed", "42"]
    proc = runner(args, {**env, "AIMM_CWD": lx})
    if proc.returncode != 0 or not Path(out).exists():
        tail = " | ".join((proc.stderr or proc.stdout or "").strip().splitlines()[-3:])[:400]
        code = "insufficient_vram" if "out of memory" in tail.lower() else "upscaler_failed"
        raise RoutingError(code, f"RelayVSR did not finish: {tail}")


def upscale(src: str, out: str, *, target_h: int | None = None, factor: float | None = None,
            final_size: tuple[int, int] | None = None, progress: Callable[[int, str], None] | None = None,
            runner: Runner | None = None) -> dict:
    """Upscale `src` to the target with RelayVSR and write `out` at the exact size. `final_size` sets the output
    frame exactly (Stage-2 has a fixed size); otherwise the source aspect is kept. Returns what ran (for the job's
    route trace). The caller must have unloaded the H3 model first."""
    reason = unavailable_reason()
    if reason and runner is None:
        raise RoutingError("missing_model_piece", f"The RelayVSR upscaler is not available: {reason}.",
                           {"missing_pieces": [{"role": "upscaler", "reason": reason}]})
    runner = runner or _run_in_lightx2v
    probe = media.probe(src)
    p = plan(probe.width, probe.height, final_size[1] if final_size else target_h, factor)
    if final_size:
        p.final = (_even(final_size[0]), _even(final_size[1]))
    work = Path(out).parent / f"relayvsr_{uuid.uuid4().hex[:8]}"
    work.mkdir(parents=True, exist_ok=True)
    t0, current, runs = time.time(), src, 0
    total = sum(ps.tiles for ps in p.passes)
    hevc = p.final[0] > 4096   # H.264 levels stop below 8K
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    finished = False
    for i, ps in enumerate(p.passes, start=1):
        nxt = str(work / f"pass{i}.mp4")
        if ps.tiles == 1:
            runs += 1
            if progress:
                progress(10 + int(75 * runs / total), f"RelayVSR pass {i} of {len(p.passes)}")
            run_pass(current, nxt, work, runner)
        else:
            tiles = plan_tiles(ps.src[0], ps.src[1], TILE_MAX[0], TILE_MAX[1])
            outs = []
            for t in tiles:
                runs += 1
                if progress:
                    progress(10 + int(75 * runs / total), f"RelayVSR pass {i}: tile {len(outs) + 1} of {len(tiles)}")
                tin = cut_tile(current, t, str(work / f"p{i}_in_{t.row}_{t.col}.mp4"))
                tout = str(work / f"p{i}_out_{t.row}_{t.col}.mp4")
                run_pass(tin, tout, work, runner)
                outs.append(tout)
            if i == len(p.passes):
                # Last pass: blend, resize to the exact target, add the source audio and encode once. A separate
                # final encode of an 8K stitch costs minutes and a second generation of compression.
                if progress:
                    progress(90, "blend tiles and final encode")
                stitch(tiles, outs, 2, ps.out, out, probe.fps or 24, audio_from=src, final_size=p.final, crf=16,
                       codec="libx265" if hevc else "libx264")
                finished = True
            else:
                stitch(tiles, outs, 2, ps.out, nxt, probe.fps or 24, audio_from=None, crf=12)
        current = nxt
    if not finished:
        if progress:
            progress(90, "final encode")
        codec = ["-c:v", "libx265", "-crf", "16", "-tag:v", "hvc1", "-x265-params", "log-level=error"] if hevc else [
            "-c:v", "libx264", "-crf", "16"]
        proc = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", current, "-i", src, "-map", "0:v", "-map", "1:a?",
                               "-vf", f"scale={p.final[0]}:{p.final[1]}:flags=lanczos,setsar=1", *codec,
                               "-preset", "fast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                               "-shortest", out], capture_output=True, text=True)
        if proc.returncode != 0:
            raise RoutingError("upscaler_failed", f"The final encode failed: {(proc.stderr or '').strip()[-300:]}")
    for f in work.glob("*"):
        try:
            f.unlink()
        except OSError:
            pass
    try:
        work.rmdir()
    except OSError:
        pass
    return {"tool": "relayvsr_x2", **p.as_dict(), "model_runs": runs, "seconds": round(time.time() - t0, 1),
            "codec": "hevc" if hevc else "h264"}


def _run_in_lightx2v(args: list[str], env: dict):
    cwd = env.pop("AIMM_CWD", None)
    return subprocess.run(args, env=env, cwd=cwd, capture_output=True, text=True, timeout=4 * 3600)
