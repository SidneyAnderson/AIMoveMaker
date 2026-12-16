"""Phase 0: MiniMax-H3-Image precision ladder (December 13, 2026).

The owner judged H3-Image stills from the app's 4-bit runtime as washed out with unreadable text, and set the goal:
as much quality as the RTX 5090 can give, even if a run is slower; models may be loaded one after another. This
renders one prompt with one seed at one size through each precision so they can be compared like for like:

    A  nvfp4 transformer, nvfp4 text encoder   (what the app runs today)
    B  nvfp4 transformer, bf16 text encoder
    C  bf16 transformer,  bf16 text encoder    (the vendor's own weights: the quality ceiling)

bf16 components load from the vendor shards by mmap and are placed with partial residency (as many layers on the card
as fit, the rest streamed from disk), the text encoder and the transformer one after the other. Each run is timed
from start to finish: process start, load, every stage, save. Run by the owner on the 5090 inside WSL from the clone
root with the H3 venv, one variant per process so each starts from a clean card:

    .venvs/h3/bin/python phase0/h3_image_precision.py --transformer nvfp4 --text-encoder nvfp4
    .venvs/h3/bin/python phase0/h3_image_precision.py --transformer bf16 --text-encoder bf16

Each run writes phase0/results/precision/<variant>.json, the full canvas PNG and the 1344x768 cut the app makes
(center cover crop, LANCZOS). Nothing reads these results to pick a default: the owner judges the samples.
"""
import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

T_START = time.time()
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "phase0"))

# The prompt of the in-app comparison of December 13 (scratchpad still_ab.py), so A matches the app's own still.
PROMPT = ("A rainy harbour town at dusk, wet cobblestones reflecting warm shop windows, fishing boats moored "
          "along the quay, low fog over the water, cinematic wide shot, 35mm film look")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--transformer", choices=("nvfp4", "bf16"), default="nvfp4")
    ap.add_argument("--text-encoder", choices=("nvfp4", "bf16"), default="nvfp4")
    ap.add_argument("--size", default="5472x3072", help="generation canvas (default: the app's 16 MP plate)")
    ap.add_argument("--canvas", default="1344x768", help="the project canvas the app cuts the still to")
    ap.add_argument("--seed", type=int, default=1213)
    ap.add_argument("--prompt", default=PROMPT)
    ap.add_argument("--prompt-file", help="read the prompt from this file (the vendor expects a long description)")
    ap.add_argument("--tag", default="", help="suffix for the output names, so runs of other prompts keep apart")
    ap.add_argument("--max-others-gb", type=float, default=3.5,
                    help="VRAM other programs may hold when the run starts (recorded; more only means more streaming)")
    args = ap.parse_args(argv)
    if args.prompt_file:
        args.prompt = Path(args.prompt_file).read_text(encoding="utf-8").strip()
    variant = f"tr-{args.transformer}__te-{args.text_encoder}" + (f"__{args.tag}" if args.tag else "")
    out_dir = ROOT / "phase0" / "results" / "precision"
    out_dir.mkdir(parents=True, exist_ok=True)
    result = {"model_key": "minimax_h3_image", "variant": variant, "transformer_precision": args.transformer,
              "text_encoder_precision": args.text_encoder, "size": args.size, "canvas": args.canvas,
              "seed": args.seed, "prompt": args.prompt, "started_at": _now(), "timing_s": {}, "status": "error"}

    def write() -> int:
        result["finished_at"] = _now()
        result["timing_s"]["total_wall"] = round(time.time() - T_START, 1)
        path = out_dir / f"{variant}.json"
        path.write_text(json.dumps(result, indent=2) + "\n")
        print(f"wrote {path} ({result['status']}, {result['timing_s']['total_wall']} s)", flush=True)
        return 0 if result["status"] == "done" else 1

    import torch

    result["timing_s"]["import_torch"] = round(time.time() - T_START, 1)
    if not torch.cuda.is_available():
        result["errors"] = ["No CUDA device: Phase 0 runs on the owner's GPU."]
        return write()
    from backend.config import get_settings
    from backend.engines.h3_image_runtime import H3ImageRuntime, checkpoints_from_settings, with_precision
    from backend.resolutions import apply_center_downscale
    from vram_fit import get_hardware_info, get_runtime_info, redact, wait_for_clear_card

    settings = get_settings()
    image_dir = str(Path(settings.IMAGE_MODEL_ROOT) / "MiniMax-H3-Image")
    result.update(runtime=get_runtime_info(), hardware=get_hardware_info())
    w, h = (int(v) for v in args.size.lower().split("x"))
    cw, ch = (int(v) for v in args.canvas.lower().split("x"))
    try:
        ckpts = with_precision(checkpoints_from_settings(image_dir, settings), args.transformer, args.text_encoder)
    except Exception as exc:  # noqa: BLE001
        result.update(status="missing_weights", errors=[redact(str(exc))])
        return write()
    t = time.time()
    free, total = torch.cuda.mem_get_info()
    result["others_at_start_gb"] = round((total - free) / 1e9, 2)
    busy = wait_for_clear_card(max_others_gb=args.max_others_gb)
    result["timing_s"]["wait_for_clear_card"] = round(time.time() - t, 1)
    if busy:
        result["errors"] = [busy]
        return write()

    rt = H3ImageRuntime(ckpts)
    try:
        t = time.time()
        rt.load()
        result["timing_s"]["load_pipeline"] = round(time.time() - t, 1)
        t = time.time()
        out = rt.render(args.prompt, width=w, height=h, seed=args.seed)
        result["timing_s"]["render"] = round(time.time() - t, 1)
        result["stages"] = out.stages  # per stage: wall_s, VRAM peaks (GiB), RAM peak
        streamed = {}
        for name in ("_te_stream", "_tr_stream"):
            files = getattr(getattr(rt, name, None), "files", None)
            if files is not None:  # streamed layers read from their shards (FileStager, December 15, 2026)
                streamed[name.strip("_")] = {"file_layers": len(files.layers), "read_gb": round(files.read_bytes / 1024**3, 1),
                                             "read_s": round(files.read_s, 1)}
        result["file_streaming"] = streamed
        for row in out.stages:
            result["timing_s"][f"stage:{row.get('stage')}"] = row.get("wall_s")
        t = time.time()
        full = out_dir / f"{variant}_{w}x{h}.png"
        out.image.save(full)
        cut = apply_center_downscale(out.image, cw, ch)
        cut_path = out_dir / f"{variant}_{cw}x{ch}.png"
        cut.save(cut_path)
        result["timing_s"]["save"] = round(time.time() - t, 1)
        result.update(status="done", peak_reserved_gb=out.peak_reserved_gb, peak_allocated_gb=out.peak_allocated_gb,
                      placements=out.placements, canvas_generated=f"{out.canvas[0]}x{out.canvas[1]}",
                      full_path=str(full.relative_to(ROOT)), cut_path=str(cut_path.relative_to(ROOT)))
    except Exception as exc:  # noqa: BLE001
        import traceback

        result["errors"] = [redact(f"{type(exc).__name__}: {exc}")[:2000], redact(traceback.format_exc())[-3000:]]
    finally:
        t = time.time()
        rt.unload()
        result["timing_s"]["unload"] = round(time.time() - t, 1)
    return write()


if __name__ == "__main__":
    sys.exit(main())
