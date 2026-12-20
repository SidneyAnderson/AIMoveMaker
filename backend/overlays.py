"""Timed text overlays (callouts and title cards) burned into a finished render (trailer feature 2).

Each overlay is drawn once to a transparent PNG with Pillow at the export size, then composited by ffmpeg with
`overlay` over its time window, with optional alpha fades. Pillow does the text so the burn does not depend on an
ffmpeg build with libfreetype / drawtext. CPU only.

Limits: one style per overlay (no per-word styling), no motion (static position), word-wrap by width.

A style `backdrop` colour fills the whole frame under the text (a title card the picture dissolves into, with the
overlay's fade-in as the dissolve). With a backdrop the text may be empty: a plain colour card.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

POSITIONS = ("top", "upper_third", "center", "lower_third", "bottom", "top_left", "top_right", "bottom_left",
             "bottom_right", "custom")

_FONT_CANDIDATES = {
    "serif": ["DejaVuSerif.ttf", "LiberationSerif-Regular.ttf", "NotoSerif-Regular.ttf", "Georgia.ttf",
              "times.ttf"],
    "serif_bold": ["DejaVuSerif-Bold.ttf", "LiberationSerif-Bold.ttf", "NotoSerif-Bold.ttf", "georgiab.ttf",
                   "timesbd.ttf"],
    "sans": ["DejaVuSans.ttf", "LiberationSans-Regular.ttf", "NotoSans-Regular.ttf", "arial.ttf"],
    "sans_bold": ["DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "NotoSans-Bold.ttf", "arialbd.ttf"],
}
_FONT_DIRS = ["/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.fonts"), "C:/Windows/Fonts",
              "/mnt/c/Windows/Fonts"]

DEFAULT_STYLE = {"font": "serif", "bold": False, "size": 0.055, "color": "#F5E6C4", "outline": 2,
                 "outline_color": "#000000", "shadow": True, "box": False, "box_color": "#000000",
                 "box_opacity": 0.45, "align": "center", "max_width": 0.8, "uppercase": False,
                 "backdrop": None, "backdrop_opacity": 1.0}


@dataclass
class Overlay:
    text: str
    start_ms: int
    duration_ms: int
    position: str = "lower_third"
    x: float | None = None
    y: float | None = None
    style: dict = field(default_factory=dict)
    fade_in_ms: int = 250
    fade_out_ms: int = 250


def _is_hex(color) -> bool:
    c = str(color or "").lstrip("#")
    return len(c) in (3, 6) and all(ch in "0123456789abcdefABCDEF" for ch in c)


def validate_overlay(data: dict) -> list[str]:
    problems = []
    style = data.get("style") or {}
    backdrop = style.get("backdrop") if isinstance(style, dict) else None
    if not str(data.get("text") or "").strip() and not backdrop:
        problems.append("text is required (or a style.backdrop colour for a plain card).")
    if int(data.get("start_ms", 0) or 0) < 0:
        problems.append("start_ms must be 0 or more.")
    if int(data.get("duration_ms", 0) or 0) <= 0:
        problems.append("duration_ms must be more than 0.")
    pos = data.get("position", "lower_third")
    if pos not in POSITIONS:
        problems.append(f"position must be one of {list(POSITIONS)}.")
    if pos == "custom":
        for k in ("x", "y"):
            v = data.get(k)
            if v is None or not 0.0 <= float(v) <= 1.0:
                problems.append(f"{k} must be between 0 and 1 for a custom position.")
    if not isinstance(style, dict):
        problems.append("style must be an object.")
    else:
        if backdrop is not None and not _is_hex(backdrop):
            problems.append("style.backdrop is a hex colour such as #041326.")
        opacity = style.get("backdrop_opacity")
        if opacity is not None and not 0.0 <= float(opacity) <= 1.0:
            problems.append("style.backdrop_opacity is between 0 and 1.")
        size = style.get("size")
        if size is not None and not (0.01 <= float(size) <= 0.3 or 8 <= float(size) <= 400):
            problems.append("style.size is a fraction of the frame height (0.01-0.3) or pixels (8-400).")
    fi, fo, d = int(data.get("fade_in_ms") or 0), int(data.get("fade_out_ms") or 0), int(data.get("duration_ms") or 0)
    if fi < 0 or fo < 0 or (d and fi + fo > d):
        problems.append("fade_in_ms + fade_out_ms must fit inside duration_ms.")
    return problems


def find_font(kind: str = "serif", bold: bool = False, explicit: str | None = None) -> str | None:
    if explicit and Path(explicit).is_file():
        return explicit
    env = os.environ.get("MM_OVERLAY_FONT")
    if env and Path(env).is_file():
        return env
    names = _FONT_CANDIDATES.get(f"{kind}_bold" if bold else kind) or _FONT_CANDIDATES["serif"]
    for d in _FONT_DIRS:
        if not os.path.isdir(d):
            continue
        for root, _dirs, files in os.walk(d):
            for n in names:
                if n in files:
                    return os.path.join(root, n)
    return None


def _rgba(color: str, alpha: float = 1.0) -> tuple[int, int, int, int]:
    c = str(color or "#FFFFFF").lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    try:
        r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    except ValueError:
        r, g, b = 255, 255, 255
    return r, g, b, int(255 * max(0.0, min(1.0, alpha)))


def _wrap(draw, text: str, font, max_w: int) -> list[str]:
    lines = []
    for para in text.split("\n"):
        words, cur = para.split(), ""
        for w in words:
            trial = f"{cur} {w}".strip()
            if cur and draw.textlength(trial, font=font) > max_w:
                lines.append(cur)
                cur = w
            else:
                cur = trial
        lines.append(cur)
    return lines


def anchor_xy(position: str, frame: tuple[int, int], block: tuple[int, int], x=None, y=None) -> tuple[int, int]:
    """Top-left of a text block for a named position (5% safe margin)."""
    W, H = frame
    w, h = block
    m = int(0.05 * min(W, H))
    cx = (W - w) // 2
    table = {
        "top": (cx, m), "upper_third": (cx, H // 3 - h // 2), "center": (cx, (H - h) // 2),
        "lower_third": (cx, 2 * H // 3 + (H // 3 - h) // 2 - m // 2), "bottom": (cx, H - h - m),
        "top_left": (m, m), "top_right": (W - w - m, m), "bottom_left": (m, H - h - m),
        "bottom_right": (W - w - m, H - h - m),
    }
    if position == "custom" and x is not None and y is not None:
        return int(float(x) * W - w / 2), int(float(y) * H - h / 2)
    return table.get(position, table["lower_third"])


def render_overlay_png(ov: Overlay, size: tuple[int, int], out: str) -> dict:
    from PIL import Image, ImageDraw, ImageFont

    W, H = size
    st = {**DEFAULT_STYLE, **(ov.style or {})}
    px = float(st["size"])
    px = int(px * H) if px <= 1 else int(px)
    path = find_font(st.get("font", "serif"), bool(st.get("bold")), st.get("font_path"))
    font = ImageFont.truetype(path, px) if path else ImageFont.load_default(size=px)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if st.get("backdrop"):
        draw.rectangle([0, 0, W, H], fill=_rgba(st["backdrop"], float(st.get("backdrop_opacity", 1.0))))
    text = ov.text.upper() if st.get("uppercase") else ov.text
    if not text.strip():
        img.save(out)
        return {"font": path or "pillow-default", "px": px, "box": [0, 0, W, H], "lines": 0}
    lines = _wrap(draw, text, font, int(float(st["max_width"]) * W))
    spacing = int(px * 0.25)
    bbox = draw.multiline_textbbox((0, 0), "\n".join(lines), font=font, spacing=spacing, align=st["align"],
                                   stroke_width=int(st["outline"]))
    bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x0, y0 = anchor_xy(ov.position, size, (bw, bh), ov.x, ov.y)
    if st.get("box"):
        pad = int(px * 0.4)
        draw.rectangle([x0 - pad, y0 - pad, x0 + bw + pad, y0 + bh + pad],
                       fill=_rgba(st["box_color"], float(st["box_opacity"])))
    if st.get("shadow"):
        off = max(1, px // 24)
        draw.multiline_text((x0 - bbox[0] + off, y0 - bbox[1] + off), "\n".join(lines), font=font,
                            fill=(0, 0, 0, 150), spacing=spacing, align=st["align"])
    draw.multiline_text((x0 - bbox[0], y0 - bbox[1]), "\n".join(lines), font=font, fill=_rgba(st["color"]),
                        spacing=spacing, align=st["align"], stroke_width=int(st["outline"]),
                        stroke_fill=_rgba(st["outline_color"]))
    img.save(out)
    return {"font": path or "pillow-default", "px": px, "box": [x0, y0, bw, bh], "lines": len(lines)}


def overlay_filter_graph(overlays: list[Overlay]) -> tuple[str, str]:
    """filter_complex for input 0 (the video) plus one looped PNG input per overlay (inputs 1..n)."""
    graph, last = [], "[0:v]"
    for i, ov in enumerate(overlays, start=1):
        s, d = ov.start_ms / 1000, ov.duration_ms / 1000
        chain = ["format=rgba"]
        if ov.fade_in_ms:
            chain.append(f"fade=t=in:st=0:d={ov.fade_in_ms / 1000:.3f}:alpha=1")
        if ov.fade_out_ms:
            chain.append(f"fade=t=out:st={max(0.0, d - ov.fade_out_ms / 1000):.3f}:d={ov.fade_out_ms / 1000:.3f}:alpha=1")
        chain.append(f"setpts=PTS-STARTPTS+{s:.3f}/TB")
        graph.append(f"[{i}:v]{','.join(chain)}[t{i}]")
        nxt = f"[v{i}]"
        graph.append(f"{last}[t{i}]overlay=0:0:eof_action=pass:enable='between(t,{s:.3f},{s + d:.3f})'{nxt}")
        last = nxt
    return ";".join(graph), last


def burn_overlays(src: str, out: str, overlays: list[Overlay], size: tuple[int, int], fps: int = 24) -> dict:
    """Burn the overlays into `src`, copying its audio. Returns a summary for route_trace."""
    if not overlays:
        raise ValueError("no overlays")
    with tempfile.TemporaryDirectory() as tmp:
        args = ["ffmpeg", "-y", "-v", "error", "-i", src]
        fonts = []
        for i, ov in enumerate(overlays):
            png = str(Path(tmp) / f"ov{i:03d}.png")
            fonts.append(render_overlay_png(ov, size, png)["font"])
            # One second past the window: a picture input that stops on its last frame's timestamp makes the
            # overlay filter pass the frame at the window's end through bare. `enable` still trims it to the window.
            args += ["-loop", "1", "-framerate", str(fps), "-t", f"{ov.duration_ms / 1000 + 1:.3f}", "-i", png]
        graph, last = overlay_filter_graph(overlays)
        args += ["-filter_complex", graph, "-map", last, "-map", "0:a?", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                 "-crf", "16", "-c:a", "copy", "-movflags", "+faststart", out]
        r = subprocess.run(args, capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"could not burn the text overlays: {r.stderr.strip()[-400:]}")
    return {"overlays": len(overlays), "fonts": sorted(set(fonts))}
