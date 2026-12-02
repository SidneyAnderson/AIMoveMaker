"""Tiled video upscaling: split, upscale each tile, blend the seams (RelayVSR 8K on a 32 GB card).

Measured December 2, 2026 on the RTX 5090: RelayVSR X2 fits a 2048x1152 input in one piece (about 25.8 GB), but a
4096x2304 input (8K output) needs more than 31 GB even with block offload. So large inputs are cut into an
overlapping grid, each tile is upscaled on its own, and the results are blended with linear ramps across the
overlaps. Tiles are cut near-lossless so compression does not stack.

Planning helpers (`plan_tiles`) have no heavy imports. `stitch` needs only numpy and the system ffmpeg (tiles are
decoded through ffmpeg pipes), so it runs in any of the app's environments.
"""
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Tile:
    row: int
    col: int
    x: int
    y: int
    w: int
    h: int


def _starts(total: int, tile: int, count: int) -> list[int]:
    if count == 1:
        return [0]
    step = (total - tile) / (count - 1)
    return [int(round(i * step / 2) * 2) for i in range(count)]


def plan_tiles(width: int, height: int, max_w: int = 1536, max_h: int = 896, min_overlap: int = 128,
               multiple: int = 64) -> list[Tile]:
    """Smallest grid of equal tiles (sizes a multiple of `multiple`) that covers the frame with at least
    `min_overlap` pixels shared between neighbours. A frame that already fits is one tile."""
    def axis(total: int, limit: int) -> tuple[int, int]:
        if total <= limit:
            return total, 1
        count = 2
        while True:
            size = -(-(total + (count - 1) * min_overlap) // count)      # ceil
            size = -(-size // multiple) * multiple
            if size <= limit:
                return min(size, total), count
            count += 1
    tw, cols = axis(width, max_w)
    th, rows = axis(height, max_h)
    xs, ys = _starts(width, tw, cols), _starts(height, th, rows)
    return [Tile(r, c, xs[c], ys[r], tw, th) for r in range(rows) for c in range(cols)]


def cut_tile(src: str, tile: Tile, out: str) -> str:
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-vf", f"crop={tile.w}:{tile.h}:{tile.x}:{tile.y}",
                    "-an", "-c:v", "libx264", "-crf", "6", "-preset", "fast", "-pix_fmt", "yuv420p", out], check=True)
    return out


def ramp(length: int, lead: int, trail: int):
    """Blend weights along one axis: rise over `lead` pixels at the start, fall over `trail` at the end."""
    import numpy as np

    w = np.ones(length, dtype=np.float32)
    if lead > 0:
        w[:lead] = (np.arange(lead, dtype=np.float32) + 0.5) / lead
    if trail > 0:
        w[length - trail:] = (np.arange(trail, dtype=np.float32)[::-1] + 0.5) / trail
    return w


def stitch(tiles: list[Tile], tile_videos: list[str], scale: int, out_size: tuple[int, int], out: str, fps: float,
           audio_from: str | None = None, final_size: tuple[int, int] | None = None, crf: int = 16,
           codec: str = "libx265") -> str:
    """Blend the upscaled tiles back into one video. `final_size` adds a lanczos resize (for example 8192x4608 to
    7680x4320). HEVC by default, because H.264 levels stop below 8K."""
    import numpy as np

    W, H = out_size
    rows, cols = max(t.row for t in tiles) + 1, max(t.col for t in tiles) + 1
    weights = []
    for t in tiles:
        x0, y0, w, h = t.x * scale, t.y * scale, t.w * scale, t.h * scale
        left = next((o for o in tiles if o.row == t.row and o.col == t.col - 1), None)
        right = next((o for o in tiles if o.row == t.row and o.col == t.col + 1), None)
        up = next((o for o in tiles if o.col == t.col and o.row == t.row - 1), None)
        down = next((o for o in tiles if o.col == t.col and o.row == t.row + 1), None)
        wx = ramp(w, (left.x + left.w - t.x) * scale if left else 0, (t.x + t.w - right.x) * scale if right else 0)
        wy = ramp(h, (up.y + up.h - t.y) * scale if up else 0, (t.y + t.h - down.y) * scale if down else 0)
        weights.append((x0, y0, w, h, (wy[:, None] * wx[None, :])[:, :, None]))
    norm = np.zeros((H, W, 1), dtype=np.float32)
    for x0, y0, w, h, wt in weights:
        norm[y0:y0 + h, x0:x0 + w] += wt
    norm = np.maximum(norm, 1e-6)

    vf = ["-vf", f"scale={final_size[0]}:{final_size[1]}:flags=lanczos"] if final_size and final_size != (W, H) else []
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", f"{fps:g}",
           "-i", "-"]
    if audio_from:
        cmd += ["-i", audio_from, "-map", "0:v", "-map", "1:a?", "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
    cmd += [*vf, "-c:v", codec, "-crf", str(crf), "-preset", "fast", "-pix_fmt", "yuv420p",
            *(["-tag:v", "hvc1", "-x265-params", "log-level=error"] if codec == "libx265" else []), "-shortest", out]
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    enc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    # Each tile is decoded by its own ffmpeg process, scaled to exactly its slot, as raw RGB frames.
    decoders = [subprocess.Popen(["ffmpeg", "-v", "error", "-i", path, "-vf", f"scale={w}:{h}:flags=lanczos",
                                  "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
                for path, (_, _, w, h, _) in zip(tile_videos, weights)]
    frames = 0
    try:
        while True:
            canvas = np.zeros((H, W, 3), dtype=np.float32)
            done = False
            for dec, (x0, y0, w, h, wt) in zip(decoders, weights):
                raw = dec.stdout.read(w * h * 3)
                if len(raw) < w * h * 3:
                    done = True
                    break
                canvas[y0:y0 + h, x0:x0 + w] += np.frombuffer(raw, np.uint8).reshape(h, w, 3).astype(np.float32) * wt
            if done:
                break
            enc.stdin.write(np.clip(canvas / norm + 0.5, 0, 255).astype(np.uint8).tobytes())
            frames += 1
    finally:
        for dec in decoders:
            dec.stdout.close()
            dec.kill()
            dec.wait()
        enc.stdin.close()
        enc.wait()
    if enc.returncode != 0 or frames == 0:
        raise RuntimeError(f"stitch failed (ffmpeg exit {enc.returncode}, {frames} frames, grid {rows}x{cols})")
    return out
