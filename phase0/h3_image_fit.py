"""Phase 0 for the MiniMax-H3-Image runtime the app runs (backend/engines/h3_image_runtime.py).

Measures the app's own runtime, so the result is what an image job will see: ModelOpt NVFP4 transformer
(image_transformer-modelopt-nvfp4), H3's ModelOpt NVFP4 text encoder, the two-stage encode then denoise, lean encode,
row chunking and the fast NVFP4 dequantize. Run by the owner on the RTX 5090, inside WSL, from the clone root, with
the app's settings (.env) and the H3 venv:

    .venvs/h3/bin/python phase0/h3_image_fit.py
    .venvs/h3/bin/python phase0/h3_image_fit.py --sizes 1344x768,5472x3072 --edit

Writes phase0/results/minimax_h3_image__modelopt_nvfp4__te_modelopt_nvfp4.json (the file backend/image_registry.py
reads) and one sample PNG per size. Status is pass or fail_vram only when every size ran on a card no other process
grew into; otherwise error, which the registry ignores. Nothing here fakes a measurement: no GPU, no result.
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "phase0"))

RESULT_NAME = "minimax_h3_image__modelopt_nvfp4__te_modelopt_nvfp4.json"
PROMPT = ("A photoreal wide shot of a small harbor town at dusk, wet cobblestones reflecting warm shop windows, "
          "fishing boats moored along the quay, light fog over the water, 35mm film look")
EDIT_PROMPT = "The same scene as <Picture 1>, now in heavy rain, with puddles and umbrellas on the quay."


def _size(text: str) -> tuple[int, int]:
    w, h = text.lower().split("x")
    return int(w), int(h)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sizes", default="1344x768,5472x3072",
                    help="comma list of WIDTHxHEIGHT (default: the Producer canvas and the 16:9 16 MP plate size)")
    ap.add_argument("--edit", action="store_true", help="also run one edit with the first sample as <Picture 1>")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args(argv)

    import torch

    from backend.config import get_settings
    from backend.core_video import VRAM_PASS_LINE_GB
    from backend.engines.h3_image_runtime import H3ImageRuntime, checkpoints_from_settings
    from vram_fit import RESULTS_DIR, SAMPLES_DIR, VramProbe, get_hardware_info, get_runtime_info, redact, \
        wait_for_clear_card

    settings = get_settings()
    image_dir = str(Path(settings.IMAGE_MODEL_ROOT) / "MiniMax-H3-Image")
    out_path = RESULTS_DIR / RESULT_NAME
    base = {"model_key": "minimax_h3_image", "runtime": get_runtime_info(), "precision": "nvfp4",
            "text_encoder_precision": "nvfp4", "quantized_components": ["transformer_diffusers", "text_encoder"],
            "num_inference_steps": 6, "model_path": image_dir, "vram_threshold_gb": VRAM_PASS_LINE_GB,
            "notes": "App runtime (backend/engines/h3_image_runtime.py): ModelOpt W4A16 NVFP4 transformer and H3 "
                     "text encoder, two stages (encode, release, then denoise and decode), lean encode, row "
                     "chunking, fast NVFP4 dequantize. Sizes under 4 MP generate on the vendor's 4 MP canvas."}

    def write(result: dict) -> int:
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, indent=2) + "\n")
        print(f"wrote {out_path} ({result['status']})")
        return 0 if result["status"] in ("pass", "fail_vram") else 1

    if not torch.cuda.is_available():
        return write({**base, "status": "error", "errors": ["No CUDA device: Phase 0 runs on the owner's GPU."]})
    try:
        ckpts = checkpoints_from_settings(image_dir, settings)
    except Exception as exc:  # noqa: BLE001
        return write({**base, "status": "missing_weights", "errors": [redact(str(exc))]})
    busy = wait_for_clear_card()
    if busy:
        return write({**base, "status": "error", "errors": [busy]})

    runs, errors, status = [], [], "pass"
    rt = H3ImageRuntime(ckpts)
    t0 = time.time()
    rt.load()
    load_time = time.time() - t0
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    first_sample = None
    cases = [(w, h, None) for w, h in (_size(s) for s in args.sizes.split(",") if s.strip())]
    try:
        for i, (w, h, _) in enumerate(list(cases) + ([(0, 0, "edit")] if args.edit else [])):
            edit = w == 0
            refs = None
            if edit:
                from PIL import Image

                if first_sample is None:
                    break
                refs = [Image.open(first_sample).convert("RGB")]
                w, h = refs[0].size
            with VramProbe() as probe:
                try:
                    out = rt.render(EDIT_PROMPT if edit else PROMPT, width=w, height=h, seed=args.seed,
                                    references=refs)
                except torch.cuda.OutOfMemoryError as exc:
                    out, err = None, f"OutOfMemoryError at {w}x{h}: {str(exc).splitlines()[0]}"
            peaks = probe.report()
            # The model manager resets torch's peak counters at every stage, so the probe's own peak covers only
            # the last stage. The render's peak is the largest stage peak (out.peak_*); the probe still supplies
            # min_free_gb, overflow and the shared-card check.
            for k in ("peak_vram_gb", "peak_reserved_gb", "peak_allocated_gb"):
                peaks.pop(k, None)
            row = {"size": f"{w}x{h}", "edit": edit, **peaks}
            if out is None:
                row.update(status="fail_vram", error=redact(err))
                status = "fail_vram"
            else:
                sample = SAMPLES_DIR / f"minimax_h3_image_modelopt_{'edit_' if edit else ''}{w}x{h}.png"
                out.image.save(sample)
                first_sample = first_sample or sample
                fit = out.peak_reserved_gb <= VRAM_PASS_LINE_GB and not peaks["card_overflowed"]
                row.update(peak_vram_gb=out.peak_reserved_gb, peak_reserved_gb=out.peak_reserved_gb,
                           peak_allocated_gb=out.peak_allocated_gb, stages=out.stages,
                           status="pass" if fit else "fail_vram", seconds=out.seconds,
                           canvas=f"{out.canvas[0]}x{out.canvas[1]}", placements=out.placements,
                           sample_path=str(sample.relative_to(RESULTS_DIR.parent)))
                if not fit and status == "pass":
                    status = "fail_vram"
            if peaks["card_shared_during_run"]:
                errors.append(f"another process grew into the card during {w}x{h}; the run is void")
                status = "error"
            runs.append(row)
            print(json.dumps(row), flush=True)
    except Exception as exc:  # noqa: BLE001
        errors.append(redact(f"{type(exc).__name__}: {exc}")[:2000])
        status = "error"
    finally:
        rt.unload()
    worst = max((r for r in runs), key=lambda r: r.get("peak_reserved_gb", 0), default={})
    return write({**base, "test_date": datetime.now(timezone.utc).isoformat(), "hardware": get_hardware_info(),
                  "status": status, "vram_fit": status == "pass", "peak_vram_gb": worst.get("peak_reserved_gb"),
                  "peak_reserved_gb": worst.get("peak_reserved_gb"), "peak_allocated_gb": worst.get("peak_allocated_gb"),
                  "load_time_sec": round(load_time, 1),
                  "inference_time_sec": max((r.get("seconds", 0) for r in runs), default=None),
                  "output_resolution": worst.get("size"), "component_placement": worst.get("placements"),
                  "sizes": runs, "errors": errors})


if __name__ == "__main__":
    sys.exit(main())
