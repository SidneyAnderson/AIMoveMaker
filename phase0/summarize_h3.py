#!/usr/bin/env python3
"""Write the per-model H3 results the ModelRegistry seed reads, and mark superseded H3 runs.

Phase 0 measured MiniMax H3 under many variant tags (results/<model_key>__<tags>.json). The seed reads
results/<model_key>.json, so this script writes:

  results/minimax_h3.json   FL2VA (generate_shot) on the owner's chosen base, MiniMax 4-step turbo merged
  results/h3_ref2va.json    Ref2VA (continue/edit/consistency) on the same choice

Each copies the measured fields of one clean pass (no values are edited or estimated) and adds:
  base_variants   every converted base variant that was rendered, with its own measured result
  runtime_lora    user LoRAs attached at run time on the converted base
  source_result   the file the top-level fields came from

It also adds "superseded_by" / "superseded_reason" to older H3 results that a later run replaces. Their
measured values are left unchanged.

Usage: python summarize_h3.py            (run from anywhere; reads and writes phase0/results)
"""
import json
from datetime import datetime, timezone
from pathlib import Path

R = Path(__file__).parent / "results"
TE = "__te_modelopt_nvfp4"

# Owner's pick on 2026-12-01 after side-by-side clips: "4step_minimax was the best".
CHOSEN = "turbo4"
VARIANTS = [  # (variant, label, chosen for the app)
    ("turbo4", "MiniMax 4-step turbo merged", True),
    ("turbo8", "MiniMax 8-step turbo merged", True),
    ("", "No turbo, quant only (20 steps)", True),
    ("lightx2v4", "LightX2V 4-step turbo merged (not chosen)", False),
    ("lightx2v8", "LightX2V 8-step turbo merged (not chosen)", False),
]
STEPS = {"turbo4": "__4step", "turbo8": "__8step", "": "", "lightx2v4": "__4step", "lightx2v8": "__8step"}


def name(key: str, variant: str, extra: str = "") -> str:
    mo = "__modelopt_nvfp4" + (f"_{variant}" if variant else "")
    return f"{key}__nvfp4{mo}{TE}{extra}{STEPS[variant]}.json"


def load(fname: str):
    p = R / fname
    return json.loads(p.read_text()) if p.exists() else None


def brief(d: dict, fname: str) -> dict:
    keys = ("status", "vram_fit", "peak_vram_gb", "peak_allocated_gb", "load_time_sec", "inference_time_sec",
            "num_inference_steps", "test_date", "modelopt_transformer", "lora")
    return {**{k: d.get(k) for k in keys}, "result_file": fname}


def summarize(key: str, transformer: str, lora_files: list) -> dict:
    src = name(key, CHOSEN)
    base = load(src)
    if not base or base.get("status") != "pass":
        raise SystemExit(f"{src} is missing or not a pass; nothing written for {key}")
    variants = []
    for variant, label, chosen in VARIANTS:
        fname = name(key, variant)
        d = load(fname)
        if d:
            variants.append({"variant": variant or "plain", "label": label, "chosen": chosen,
                             "checkpoint_folder": f"{transformer}-modelopt-nvfp4" + (f"-{variant}" if variant else ""),
                             **brief(d, fname)})
    loras = []
    for fname, method in lora_files:
        d = load(fname)
        if d:
            loras.append({"lora_add": method, **brief(d, fname)})
    out = {k: v for k, v in base.items() if k not in ("superseded_by", "superseded_reason")}
    out.update({
        "source_result": src,
        "summary_written": datetime.now(timezone.utc).isoformat(),
        "base_variants": variants,
        "runtime_lora": loras,
        "notes": (base.get("notes", "") + " Per-model summary: top-level fields are the measured pass of the owner's "
                  "chosen base (MiniMax 4-step turbo merged, ModelOpt NVFP4, converted text encoder). Every chosen base "
                  "variant passes at the same peak; see base_variants. User LoRAs at run time need the in-place LoRA "
                  "add (runtime_lora, lora_add=inplace); PEFT's own add costs about 1.9 GB more."),
    })
    return out


def mark(fname: str, by, reason: str) -> None:
    p = R / fname
    if not p.exists():
        return
    d = json.loads(p.read_text())
    d["superseded_by"], d["superseded_reason"] = by, reason
    p.write_text(json.dumps(d, indent=2, default=str))
    print(f"marked {fname}")


def main() -> int:
    L3 = "__lora_mvmt_h3_lora_v1_+h3_cinematic_v2+nafasp_h3_lora_v"
    L2 = "__lora_Instapic_M3_V3+MMH3-RealismSlid"
    L1 = "__lora_Instapic_M3_V3"
    fl2va = summarize("minimax_h3", "transformer", [
        (name("minimax_h3", "turbo4", L1 + "__inplace"), "inplace"),
        (name("minimax_h3", "turbo4", L3), "peft"),
        (name("minimax_h3", "turbo4", L3 + "__inplace"), "inplace"),
    ])
    ref2va = summarize("h3_ref2va", "transformer_ref", [
        (name("h3_ref2va", "turbo4", L2 + "__inplace"), "inplace"),
        (name("h3_ref2va", "turbo4", L3 + "__inplace"), "inplace"),
    ])
    for key, data in (("minimax_h3", fl2va), ("h3_ref2va", ref2va)):
        (R / f"{key}.json").write_text(json.dumps(data, indent=2, default=str))
        print(f"wrote {key}.json from {data['source_result']}: {data['status']} at {data['peak_vram_gb']} GB")

    fl, rf = "minimax_h3.json", "h3_ref2va.json"
    old = ("Earlier method: torchao NVFP4 applied at load and/or the turbo LoRA attached at run time, measured "
           "before 2026-11-30, when a peak-counter reset after the text-encoder stage under-reported the peak. "
           "Replaced by the ModelOpt NVFP4 converted bases.")
    for f in ("minimax_h3__nvfp4.json", "minimax_h3__nvfp4__te_modelopt_nvfp4.json",
              "minimax_h3__nvfp4__lora_minimax_h3_fl2v_turbo_4step_v1.0_768p_co__4step.json",
              "minimax_h3__nvfp4__lora_minimax_h3_fl2v_turbo_8step_v1.0_comfyui__8step.json",
              "minimax_h3__nvfp4__te_modelopt_nvfp4__lora_minimax_h3_fl2v_turbo_4step_v1.0_768p_co__4step.json",
              "minimax_h3__nvfp4__te_modelopt_nvfp4__lora_minimax_h3_fl2v_turbo_8step_v1.0_comfyui__8step.json"):
        mark(f, fl, old)
    diag = ("Diagnostic run (--stage-log) from 2026-11-30; its error status came from a probe race fixed the same day. "
            "Re-measured cleanly in batch 23.")
    mark("minimax_h3__nvfp4__modelopt_nvfp4_turbo4__te_modelopt_nvfp4__4step__stagelog.json", fl, diag)
    mark("h3_ref2va__nvfp4__modelopt_nvfp4_turbo4__te_modelopt_nvfp4__4step__stagelog.json", rf, diag)
    shared = ("Measured on 2026-12-01 while SolidWorks and Chrome used the GPU (card shared); not a clean measurement. "
              "The clean batch 27 runs use the in-place LoRA add.")
    for f, by in (
        (name("minimax_h3", "turbo4", L1), name("minimax_h3", "turbo4", L1 + "__inplace")),
        (name("minimax_h3", "turbo4", "__lora_Instapic_M3_V3+MMH3-RealismSlid"), fl),
        ("minimax_h3__nvfp4__modelopt_nvfp4__te_modelopt_nvfp4__lora_minimax_h3_fl2v_+Instapic_M3_V3+MMH3-RealismSlid"
         "__4step.json", fl),
        (name("h3_ref2va", "turbo4", L2), name("h3_ref2va", "turbo4", L2 + "__inplace")),
        (name("minimax_h3", "turbo4", "__lora_mvmt_h3_lora_v1_500"), name("minimax_h3", "turbo4", L3 + "__inplace")),
    ):
        mark(f, by, shared)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
