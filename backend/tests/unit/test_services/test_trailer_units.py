"""Trailer features, pure parts: audio filter, overlays, beat-sheet parser, large-group notes, Kokoro placement."""
import os
from pathlib import Path

import pytest

from backend.finishing import RenderAudio, audio_clip_filter
from backend.overlays import Overlay, anchor_xy, overlay_filter_graph, validate_overlay
from backend.script_import import ParseOptions, Source, parse_sources

ROSTER = [{"name": n, "aliases": [n.upper()]} for n in ("Deb", "Sid", "Lance", "Tara", "Jen", "Len", "Kristen",
                                                         "Nick", "Sierra")] + \
    [{"name": "DJ Bonefish", "aliases": ["Bonefish", "T-WHITEY"]}]

BEATS = """# Gala trailer

## VOICEOVER

**Beat 1 — Arrival (00:00–00:10).** Tone: regal. b1a in 00:01.0. b1b in 00:06.0.

                    HERALD (V.O.)
          Hear ye... by royal decree...

                    HERALD (V.O.)
          And the captain of this vessel... Captain Dakkar.

**Beat 2 — Finale (00:10–00:20).** b2a in 00:12.0.

                    HERALD (V.O.)
          Only the naughtiest... are invited.

## SCREENPLAY

BEAT 2 — FINALE                                            00:10–00:20

TITLE CARD: THE NAUGHTYLIST GALA

## SHOT LIST

### Beat 1 — Arrival (00:00–00:10)

**Picture.** Deb at the gangway.

**FLUX still / first frame:**

```
DEB standing at the top of a gangway, 16:9
```

**MiniMax H3 prompt (summary for the clip):**

A 10-second shot. DEB stands at the top of the gangway. TARA stands behind her.

### Beat 2 — Finale (00:10–00:20)

**MiniMax H3 prompt (summary for the clip):**

A toast: DEB, LANCE, TARA, SID, JEN and LEN together, KRISTEN and NICK together, SIERRA at the bar.
"""

VO_BIBLE = """# VO bible

## 4. Cue sheet

| Line | In | Text |
|---|---|---|
| b1a | 00:01.0 | Hear ye... by royal decree... the deep is summoning its finest. |
| b1b | 00:06.0 | And at the helm... Captain Cordelia Nemo Dakkar. |
"""

DIVE = """# Exterior dive sequence — Beat 1 picture plan

- **b1b** (propose start **00:05.0**): "And at the helm... Captain Cordelia Nemo Dakkar."

BEAT 1 — ARRIVAL                                            00:00–00:10

## 4. Shot list

### Clip A — Surface: establish, board, seal

**Duration:** 00:00.000–00:05.000 (120 frames @ 24 fps).

**FLUX still prompt (16:9, 1344×768):**

```
Wide establishing shot of a colossal submarine at a night quay
```

#### Clip A — assembled H3 prompt (120 frames, 5.000 s)

```
A 5-second shot along the quay, the hatch seals.
```

### Clip B — Dive: submerge, descent

**Duration:** 00:05.000–00:10.000 (120 frames @ 24 fps).

**MiniMax H3 i2v motion prompt (Shot 4 portion):**

```
The hull slips beneath the surface.
```
"""


def test_audio_clip_filter_trim_fades_gain_duck():
    f = audio_clip_filter(RenderAudio(path="x", start_ms=2000, end_ms=6000, volume=0.5, fade_in_ms=500,
                                      fade_out_ms=1000, trim_in_ms=250, duck_windows=[(3000, 4000), (9000, 9500)],
                                      duck_db=6))
    assert "atrim=start=0.250:duration=4.000" in f and "afade=t=in:st=0:d=0.500" in f
    assert "afade=t=out:st=3.000:d=1.000" in f and "volume=0.500" in f
    assert "between(t,1.000,2.000)" in f and "volume=0.5012" in f   # -6 dB inside the VO window, clip clock
    assert f.endswith("adelay=2000|2000")
    plain = audio_clip_filter(RenderAudio(path="x", start_ms=0))
    assert "atrim" not in plain and "afade" not in plain


def test_overlay_validation_positions_and_graph():
    assert validate_overlay({"text": "Hi", "start_ms": 0, "duration_ms": 1000}) == []
    assert validate_overlay({"text": "", "start_ms": -1, "duration_ms": 0, "position": "nowhere"})
    assert validate_overlay({"text": "x", "start_ms": 0, "duration_ms": 500, "fade_in_ms": 400, "fade_out_ms": 400})
    assert validate_overlay({"text": "x", "start_ms": 0, "duration_ms": 900, "position": "custom", "x": 2, "y": 0})
    assert anchor_xy("center", (1000, 500), (100, 50)) == (450, 225)
    assert anchor_xy("custom", (1000, 500), (100, 50), 0.5, 0.5) == (450, 225)
    graph, last = overlay_filter_graph([Overlay("A", 1000, 2000), Overlay("B", 66000, 3000)])
    assert "between(t,1.000,3.000)" in graph and "between(t,66.000,69.000)" in graph and last == "[v2]"


def test_overlay_png_draws_in_the_lower_third(tmp_path):
    from PIL import Image

    from backend.overlays import render_overlay_png

    out = tmp_path / "o.png"
    info = render_overlay_png(Overlay("HIS EXCELLENCY", 0, 1000, style={"box": True}), (640, 360), str(out))
    alpha = Image.open(out).split()[-1]
    x0, y0, w, h = info["box"]
    assert y0 > 360 // 2 and alpha.getpixel((x0 + w // 2, y0 + h // 2)) > 0 and alpha.getpixel((5, 5)) == 0



def test_overlay_backdrop_card_is_validated_and_may_have_no_text():
    card = {"text": "", "start_ms": 58500, "duration_ms": 1500, "style": {"backdrop": "#041326"}}
    assert validate_overlay(card) == []
    assert validate_overlay({**card, "style": {}})                                   # no text and no card
    assert validate_overlay({**card, "style": {"backdrop": "indigo"}})               # not a hex colour
    assert validate_overlay({**card, "style": {"backdrop": "#041326", "backdrop_opacity": 2}})


def test_overlay_backdrop_fills_the_frame_under_the_title(tmp_path):
    from PIL import Image

    from backend.overlays import render_overlay_png

    plain = tmp_path / "card.png"
    info = render_overlay_png(Overlay("", 0, 1000, style={"backdrop": "#041326"}), (640, 360), str(plain))
    im = Image.open(plain).convert("RGBA")
    assert info["lines"] == 0 and im.getpixel((5, 5)) == (4, 19, 38, 255) and im.getpixel((634, 354)) == (4, 19, 38, 255)
    titled = tmp_path / "title.png"
    info = render_overlay_png(Overlay("THE HH NAUGHTYLIST\nCITIZENS OF THE SEA!", 0, 1000, position="center",
                                      style={"backdrop": "#041326", "color": "#E8C46A"}), (640, 360), str(titled))
    im = Image.open(titled).convert("RGBA")
    x0, y0, w, h = (int(v) for v in info["box"])
    assert info["lines"] == 2 and im.getpixel((5, 5)) == (4, 19, 38, 255)
    assert any(im.getpixel((x, y0 + h // 4))[:3] != (4, 19, 38) for x in range(x0, x0 + w))    # text drawn on it

def test_parser_beat_zero_multi_file_and_no_sixty_second_assumption():
    plan = parse_sources([Source("beats.md", BEATS), Source("vo.md", VO_BIBLE),
                          Source("dive.md", DIVE, as_beat=0, title="Exterior dive")], ParseOptions(roster=ROSTER))
    nums = [b["number"] for b in plan["beats"]]
    assert nums == [0, 1, 2] and plan["total_ms"] == 30000            # three 10 s beats, not 60 s
    b0, b1, b2 = plan["beats"]
    assert (b0["start_ms"], b1["start_ms"], b2["start_ms"]) == (0, 10000, 20000)
    assert [s["label"] for s in b0["shots"]] == ["A", "B"] and b0["shots"][0]["prompt"].startswith("A 5-second")
    assert b0["shots"][1]["prompt"] == "The hull slips beneath the surface." and b0["shots"][0]["frames"] == 124
    # A 10 s beat is one H3 clip (124-345 frames in the app): 243 frames covers 10 s
    assert [s["parts"] for s in b1["shots"]] == [1] and b1["shots"][0]["frames"] == 243
    assert b1["shots"][0]["characters"] == ["Deb", "Tara"]
    assert b1["shots"][0]["still_prompt"].startswith("DEB standing")
    assert len(b2["shots"][0]["characters"]) == 9
    vo = {v["id"]: v for v in plan["vo_lines"]}
    # cue sheet wins over the old screenplay wording and the dive plan's re-time; clocks are inside Beat 1
    assert vo["b1b"]["text"].startswith("And at the helm") and vo["b1b"]["start_ms"] == 16000
    assert vo["b1a"]["start_ms"] == 11000 and vo["b2a"]["start_ms"] == 22000
    assert any("b1b" in w for w in plan["warnings"])
    (title,) = plan["callouts"]
    assert title["kind"] == "title" and title["beat"] == 2 and title["start_ms"] == 27000


def test_parser_tolerates_beatless_text_and_beat_offset():
    plan = parse_sources([Source("notes.md", "just some notes\nwith no beats")])
    assert plan["beats"] == [] and plan["sources"][0]["warnings"]
    split = parse_sources([Source("beats.md", BEATS)], ParseOptions(max_shot_ms=5875))
    assert [s["parts"] for s in split["beats"][0]["shots"]] == [2, 2]
    assert split["beats"][0]["shots"][1]["title"].endswith("(part 2 of 2)")
    shifted = parse_sources([Source("beats.md", BEATS, beat_offset=10)],
                            ParseOptions(split_long_shots=False, max_shot_ms=5875))
    assert [b["number"] for b in shifted["beats"]] == [11, 12]
    assert all(s["parts"] == 1 for b in shifted["beats"] for s in b["shots"])
    assert any("longer than one H3 clip" in w for w in shifted["warnings"])


@pytest.mark.skipif(not Path("/workspace/minimax-h3-naughtylist/trailer_six_beats_60s.md").exists(),
                    reason="the NaughtyList pack is only on the dev box")
def test_parser_on_the_naughtylist_pack():
    root = "/workspace/minimax-h3-naughtylist/"
    srcs = [Source("six", open(root + "trailer_six_beats_60s.md").read()),
            Source("vo", open(root + "trailer_voiceover_script_60s.md").read()),
            Source("dive", open(root + "plan/exterior_dive_sequence.md").read(), as_beat=0)]
    plan = parse_sources(srcs, ParseOptions(roster=ROSTER))
    assert [b["number"] for b in plan["beats"]] == [0, 1, 2, 3, 4, 5, 6] and plan["total_ms"] == 70000
    assert len(plan["vo_lines"]) == 11 and plan["callouts"][0]["text"] == "THE NAUGHTYLIST GALA"


def test_kokoro_placement_follows_staged_memory(tmp_path):
    from backend.engines.kokoro_tts import LICENSE, lang_for_voice, plan_placement
    from backend.model_manager import InsufficientMemory

    w = tmp_path / "kokoro-v1_0.pth"
    w.write_bytes(os.urandom(1024))
    assert plan_placement(w, vram_free_gb=30, ram_budget_gb=20)["placement"] == "gpu"
    assert plan_placement(w, vram_free_gb=0, ram_budget_gb=20)["placement"] == "cpu"
    with pytest.raises(InsufficientMemory):
        plan_placement(w, vram_free_gb=0, ram_budget_gb=0.1)
    assert LICENSE == "Apache-2.0" and lang_for_voice("bm_george") == "b" and lang_for_voice("af_heart") == "a"


def test_overlay_that_ends_with_the_film_covers_the_last_frame(tmp_path):
    """A title timed to end with the film is on its last frame too. Its looped picture input used to stop on the
    last frame's timestamp, so the overlay filter passed the final frame through without it (December 19, 2026:
    the end title of a 51 s film blinked off on frame 1223)."""
    import subprocess

    from backend.overlays import burn_overlays

    src, out = tmp_path / "black.mp4", tmp_path / "titled.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=320x180:r=24:d=2",
                    "-pix_fmt", "yuv420p", str(src)], check=True)
    ov = Overlay(text="", start_ms=833, duration_ms=1167, fade_in_ms=167, fade_out_ms=0,
                 style={"backdrop": "#FFFFFF"})
    burn_overlays(str(src), str(out), [ov], (320, 180), fps=24)
    lum = subprocess.run(["ffprobe", "-v", "error", "-f", "lavfi", "-i",
                          f"movie={out},signalstats", "-show_entries", "frame_tags=lavfi.signalstats.YAVG",
                          "-of", "csv=p=0"], capture_output=True, text=True, check=True).stdout.split()
    assert len(lum) == 48, len(lum)
    assert float(lum[-1]) > 200, lum[-6:]          # the last frame still has the white card
    assert float(lum[15]) < 30                       # before the card starts: black

    # A card that ends mid-film still ends on its mark (the longer picture input is trimmed by the window)
    mid = Overlay(text="", start_ms=0, duration_ms=1000, fade_in_ms=0, fade_out_ms=0, style={"backdrop": "#FFFFFF"})
    burn_overlays(str(src), str(out), [mid], (320, 180), fps=24)
    lum = subprocess.run(["ffprobe", "-v", "error", "-f", "lavfi", "-i",
                          f"movie={out},signalstats", "-show_entries", "frame_tags=lavfi.signalstats.YAVG",
                          "-of", "csv=p=0"], capture_output=True, text=True, check=True).stdout.split()
    assert float(lum[23]) > 200 and float(lum[25]) < 30, lum[20:28]
