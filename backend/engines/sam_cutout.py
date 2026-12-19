"""SAM 3.1 mask for the character composite, run as a subprocess in the audio venv (where sam3 is installed).

    python -m backend.engines.sam_cutout --image IN.png --out MASK.png --sam-dir DIR [--text person] [--box x0,y0,x1,y1]

Writes a 0/255 L mask the size of the image and prints one JSON line: {"ok": true, "score": .., "coverage": ..} or
{"ok": false, "error_code": .., "message": ..}. With a box the highest-scoring mask wins; with only text, every
instance is merged (the solo render holds one person).
"""
from __future__ import annotations

import argparse
import json
import sys


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--image", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--sam-dir", required=True)
    p.add_argument("--text")
    p.add_argument("--box")
    a = p.parse_args(argv)
    try:
        import numpy as np
        from PIL import Image

        from backend.engines.audio_tools import Sam31Masker

        box = [float(v) for v in a.box.split(",")] if a.box else None
        masker = Sam31Masker(a.sam_dir)
        masks, scores = masker.mask(a.image, a.text, None, box)
        masker.unload()
        masks = masks.detach().float().cpu().numpy() if hasattr(masks, "detach") else np.asarray(masks)
        scores = scores.detach().float().cpu().numpy() if hasattr(scores, "detach") else np.asarray(scores)
        if masks.size == 0:
            print(json.dumps({"ok": False, "error_code": "mask_empty", "message": "SAM 3.1 found no person there."}))
            return 1
        flat = masks.reshape(-1, *masks.shape[-2:])
        if box is not None and scores.size:
            best = flat[int(np.argmax(scores.reshape(-1)))]
        else:
            best = flat.max(axis=0)
        on = np.asarray(best) > 0.5
        Image.fromarray(on.astype("uint8") * 255).save(a.out)
        print(json.dumps({"ok": True, "score": float(scores.max()) if scores.size else None,
                          "instances": int(flat.shape[0]), "coverage": round(float(on.mean()), 4),
                          "load_note": getattr(masker, "load_note", None)}))
        return 0
    except Exception as exc:  # noqa: BLE001 - the worker turns this report into the job's error
        code = getattr(exc, "error_code", None) or "segmentation_failed"
        print(json.dumps({"ok": False, "error_code": code, "message": str(exc)[:400]}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
