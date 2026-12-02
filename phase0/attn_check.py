#!/usr/bin/env python3
"""
Phase 0 attention backend check (addendum R5).

Times torch scaled_dot_product_attention on this GPU with each backend forced,
so a slow default on sm_120 shows up as a number instead of a guess.
Writes phase0/results/attention_backends.json.
"""
import json
import platform
import time
from datetime import datetime, timezone
from pathlib import Path

import torch
import torch.nn.functional as F
from torch.nn.attention import SDPBackend, sdpa_kernel

RESULTS = Path(__file__).parent / "results" / "attention_backends.json"
BACKENDS = {
    "flash": SDPBackend.FLASH_ATTENTION,
    "efficient": SDPBackend.EFFICIENT_ATTENTION,
    "cudnn": SDPBackend.CUDNN_ATTENTION,
    "math": SDPBackend.MATH,
}
# (label, batch, heads, sequence length, head dim). The long case is roughly a 5 s 1024x576 video sequence.
SHAPES = [("image_1024", 1, 24, 4096, 128), ("video_long", 1, 24, 32768, 128)]


def time_call(fn, iters: int) -> float:
    fn()
    torch.cuda.synchronize()
    t0 = time.time()
    for _ in range(iters):
        fn()
    torch.cuda.synchronize()
    return (time.time() - t0) / iters * 1000


def main() -> int:
    props = torch.cuda.get_device_properties(0)
    out = {
        "test_date": datetime.now(timezone.utc).isoformat(),
        "gpu": props.name,
        "compute_capability": f"sm_{props.major}{props.minor}",
        "pytorch_version": torch.__version__,
        "cuda_version": torch.version.cuda,
        "os_release": platform.release(),
        "dtype": "bfloat16",
        "shapes": {},
    }
    for label, b, h, s, d in SHAPES:
        q, k, v = (torch.randn(b, h, s, d, device="cuda", dtype=torch.bfloat16) for _ in range(3))
        iters = 20 if s <= 4096 else 3
        row = {"seq_len": s, "heads": h, "head_dim": d}
        default_ms = time_call(lambda: F.scaled_dot_product_attention(q, k, v), iters)
        row["default_ms"] = round(default_ms, 2)
        for name, backend in BACKENDS.items():
            if name == "math" and s > 8192:
                row[f"{name}_ms"] = "skipped (memory)"
                continue
            try:
                with sdpa_kernel(backend):
                    row[f"{name}_ms"] = round(time_call(lambda: F.scaled_dot_product_attention(q, k, v), iters), 2)
            except Exception as exc:  # noqa: BLE001
                row[f"{name}_ms"] = f"unavailable: {type(exc).__name__}: {str(exc).splitlines()[0][:120]}"
        out["shapes"][label] = row
        print(label, row)
        del q, k, v
        torch.cuda.empty_cache()
    RESULTS.parent.mkdir(exist_ok=True)
    RESULTS.write_text(json.dumps(out, indent=2))
    print(f"Written {RESULTS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
