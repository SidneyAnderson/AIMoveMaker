"""Character composite (December 19, 2026): pure helpers and the worker step with a fake pipeline and a fake SAM."""
import json
import os
import subprocess

import pytest
from PIL import Image, ImageDraw

from backend import character_composite as cc
from backend.pipelines.image import ImageGenResult


def _mask(size, rect):
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).rectangle(rect, fill=255)
    return m


def test_person_box_is_validated_and_clamped_to_the_still():
    assert cc.validate_person_box([700, 30, 300, 900], 1344, 768) == (700, 30, 300, 738)
    for bad in ([700, 30, 20, 300], [-5, 30, 300, 300], [1400, 30, 300, 300], ["a", 1, 2, 3]):
        with pytest.raises(cc.CompositeError) as e:
            cc.validate_person_box(bad, 1344, 768)
        assert e.value.error_code == "person_box_invalid"


def test_solo_size_is_the_flux_whitelist_size_nearest_the_box_aspect():
    assert cc.solo_size_for(300, 740) == (768, 1344)   # tall standing person
    assert cc.solo_size_for(300, 390) == (768, 1024)
    assert cc.solo_size_for(400, 400) == (1024, 1024)  # same aspect: the larger size wins
    assert cc.solo_size_for(900, 500) == (1344, 768)


def test_prompts_lead_with_the_trigger_and_ask_for_one_person():
    p = cc.solo_prompt("SID", "waist-up, three-quarter view, smiling.")
    assert p.startswith("SID, waist-up, three-quarter view, smiling. Only this one person")
    assert cc.blend_prompt("", "a man").startswith("a man, standing naturally")


def test_placement_fills_the_box_height_from_the_head_or_from_the_bottom_edge():
    # Box floats in the still: the head goes to the box top, centred.
    p = cc.placement((100, 50, 200, 500), (600, 100, 150, 250), (1344, 768))
    assert p["anchor"] == "top" and p["scale"] == pytest.approx(0.5)
    assert p["top"] == 100 - 25 and p["left"] == int(round(675 - 200 * 0.5))
    # Box runs off the bottom edge: the solo's bottom edge lines up with the still's bottom.
    p = cc.placement((100, 40, 200, 1304), (700, 30, 300, 738), (1344, 768))
    assert p["anchor"] == "bottom"
    assert p["top"] + 1344 * p["scale"] == pytest.approx(768, abs=1)


def test_place_person_puts_the_scaled_cutout_on_a_still_sized_canvas():
    solo = Image.new("RGB", (100, 200), (200, 10, 10))
    mask = _mask((100, 200), (20, 20, 79, 199))
    rgb, alpha = cc.place_person(solo, mask, {"scale": 0.5, "left": 10, "top": 5}, (300, 200))
    assert rgb.size == alpha.size == (300, 200)
    assert alpha.getpixel((10 + 25, 5 + 50)) == 255 and alpha.getpixel((5, 5)) == 0
    assert rgb.getpixel((10 + 25, 5 + 50))[0] > 150


def test_colour_match_moves_the_person_toward_the_old_person_only_inside_the_alpha():
    rgb = Image.new("RGB", (64, 64), (200, 200, 200))
    alpha = _mask((64, 64), (0, 0, 31, 63))
    ref = Image.new("RGB", (64, 64), (100, 60, 40))
    out = cc.match_colour(rgb, alpha, ref, Image.new("L", (64, 64), 255), amount=1.0)
    assert out.getpixel((10, 10)) == pytest.approx((100, 60, 40), abs=2)
    assert out.getpixel((50, 10)) == (200, 200, 200)
    assert cc.match_colour(rgb, alpha, ref, Image.new("L", (64, 64), 255), amount=0) is rgb


def test_blend_mask_never_touches_the_new_persons_interior():
    new = _mask((200, 200), (60, 40, 139, 199))
    old = _mask((200, 200), (40, 30, 159, 199))
    m = cc.blend_mask(new, old, band_px=4)
    assert m.getpixel((100, 120)) == 0            # interior: the solo render, kept
    assert m.getpixel((60, 120)) == 255           # silhouette edge band
    assert m.getpixel((45, 120)) == 255           # old person's leftover outside the new silhouette
    assert m.getpixel((5, 5)) == 0                # untouched scene
    region = cc.blend_region(m, (200, 200))
    assert region[0] <= 36 and region[0] + region[2] >= 163


def test_run_sam_mask_builds_the_audio_venv_command_and_maps_failures():
    seen = {}

    def ok(args, env):
        seen["args"], seen["env"] = args, env
        return subprocess.CompletedProcess(args, 0, stdout='noise\n{"ok": true, "score": 0.9, "coverage": 0.2}\n', stderr="")

    rep = cc.run_sam_mask("in.png", "out.png", "/sam", box_xyxy=[1, 2, 3, 4], runner=ok, python="/py")
    assert rep["score"] == 0.9
    assert seen["args"][:3] == ["/py", "-m", "backend.engines.sam_cutout"] and "--box" in seen["args"]
    assert seen["args"][seen["args"].index("--box") + 1] == "1.0,2.0,3.0,4.0"
    assert "PYTHONPATH" in seen["env"]

    def empty(args, env):
        return subprocess.CompletedProcess(args, 1, stdout=json.dumps({"ok": False, "error_code": "mask_empty",
                                                                       "message": "none"}), stderr="")

    with pytest.raises(cc.CompositeError) as e:
        cc.run_sam_mask("in.png", "out.png", "/sam", text="person", runner=empty, python="/py")
    assert e.value.error_code == "mask_empty"


class _Pipe:
    """Fake image pipeline: the solo render is a red figure on grey; the inpaint paints its mask region blue."""

    def __init__(self):
        self.calls = []

    def generate_t2i(self, **kw):
        self.calls.append(("t2i", kw))
        img = Image.new("RGB", (kw["width"], kw["height"]), (128, 128, 128))
        ImageDraw.Draw(img).rectangle((kw["width"] // 4, 64, 3 * kw["width"] // 4, kw["height"] - 1), fill=(220, 20, 20))
        path = os.path.join(kw["output_dir"], "solo_out.png")
        img.save(path)
        return ImageGenResult(output_path=path, width=img.width, height=img.height, seed_used=1, file_size_bytes=1)

    def unload(self):
        self.calls.append(("unload", {}))

    def generate_inpaint(self, **kw):
        self.calls.append(("inpaint", kw))
        src = Image.open(kw["source_image_path"]).convert("RGB")
        mask = Image.open(kw["mask_image_path"]).convert("L")
        out = Image.composite(Image.new("RGB", src.size, (0, 0, 255)), src, mask)
        path = os.path.join(kw["output_dir"], "blend_out.png")
        out.save(path)
        return ImageGenResult(output_path=path, width=out.width, height=out.height, seed_used=1, file_size_bytes=1)


def _fake_sam(tmp_path):
    """Stand-in for the audio-venv subprocess: red pixels are the person in the solo, the box is the old person."""

    def run(args, env):
        a = dict(zip(args[3::2], args[4::2]))
        img = Image.open(a["--image"]).convert("RGB")
        if "--box" in a:
            x0, y0, x1, y1 = (int(float(v)) for v in a["--box"].split(","))
            m = _mask(img.size, (x0 + 10, y0 + 10, x1 - 10, y1 - 1))
        else:
            m = img.point(lambda v: 0).convert("L")
            px = img.load()
            mp = m.load()
            for yy in range(img.height):
                for xx in range(img.width):
                    r, g, b = px[xx, yy]
                    mp[xx, yy] = 255 if r > 180 and g < 80 else 0
        m.save(a["--out"])
        return subprocess.CompletedProcess(args, 0, stdout='{"ok": true, "score": 0.9}', stderr="")
    return run


def _worker_setup(tmp_path, monkeypatch, **extra):
    monkeypatch.setattr(cc, "sam_python", lambda: tmp_path / "py")
    plate = Image.new("RGB", (1344, 768), (30, 90, 30))
    ImageDraw.Draw(plate).rectangle((720, 60, 980, 767), fill=(10, 10, 60))  # the generic man already there
    plate_path = tmp_path / "plate.png"
    plate.save(plate_path)
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    box = [700, 30, 300, 738]
    comp = {"person_box": box, "solo_size": list(cc.solo_size_for(300, 738)), "solo_prompt": "SID, solo",
            "blend_prompt": "SID, blend", "blend_strength": 0.75, "colour_match": 0.0, "remove_existing": True,
            "plate_prompt": "empty room", "band_px": 6, "sam_dir": "/sam", **extra}
    params = {"source_image_path": str(plate_path), "composite": comp}
    gen = {"model_path": "/flux", "positive_prompt": "SID, blend", "negative_prompt": "", "width": 1344, "height": 768,
           "steps": 28, "cfg_scale": 3.5, "seed": 202, "seed_mode": "fixed", "lora_stack": [{"name": "SID"}],
           "output_dir": str(out_dir), "progress_callback": None}
    orig = cc.run_sam_mask
    monkeypatch.setattr(cc, "run_sam_mask", lambda *a, **k: orig(*a, **dict(k, runner=_fake_sam(tmp_path))))
    return params, gen, out_dir


def test_worker_cleans_the_plate_then_places_and_blends_only_the_edges(tmp_path, monkeypatch):
    from backend.tasks import generation_tasks as gt

    params, gen, out_dir = _worker_setup(tmp_path, monkeypatch)
    pipe = _Pipe()
    result = gt._run_character_composite(pipe, gen, params)

    assert [c[0] for c in pipe.calls] == ["t2i", "unload", "inpaint", "inpaint"]
    t2i = pipe.calls[0][1]
    assert (t2i["width"], t2i["height"]) == (768, 1344) and t2i["positive_prompt"] == "SID, solo"
    assert t2i["lora_stack"] == [{"name": "SID"}]
    plate_pass, blend = pipe.calls[2][1], pipe.calls[3][1]
    # The clean plate paints the old person out at full strength with no LoRA, so it cannot draw the character.
    assert plate_pass["positive_prompt"] == "empty room" and plate_pass["denoise_strength"] == 1.0
    assert plate_pass["lora_stack"] == []
    assert blend["positive_prompt"] == "SID, blend" and blend["denoise_strength"] == 0.75
    assert blend["lora_stack"] == [{"name": "SID"}]
    out = Image.open(result.output_path).convert("RGB")
    assert out.size == (1344, 768) and (result.width, result.height) == (1344, 768)
    assert out.getpixel((850, 400))[0] > 180         # the solo person's interior is kept as rendered (red)
    assert out.getpixel((100, 100)) == (30, 90, 30)  # the scene outside the edited regions is untouched
    assert out.getpixel((975, 700)) == (0, 0, 255)   # the old man's edge beside the new figure was painted over
    assert not os.path.exists(out_dir / "solo_out.png")  # the solo render is a working file, not a second output


def test_worker_remove_boxes_paint_out_an_arm_outside_the_person_box(tmp_path, monkeypatch):
    """The old person's arm reaches left of person_box; a remove box over it joins the clean plate's mask, and the
    new person still lands centred on person_box."""
    from backend.tasks import generation_tasks as gt

    params, gen, _ = _worker_setup(tmp_path, monkeypatch, remove_boxes=[[400, 500, 200, 120]])
    pipe = _Pipe()
    out = Image.open(gt._run_character_composite(pipe, gen, params).output_path).convert("RGB")
    assert [c[0] for c in pipe.calls] == ["t2i", "unload", "inpaint", "inpaint"]
    assert out.getpixel((500, 560)) == (0, 0, 255)   # inside the remove box: painted by the clean plate
    assert out.getpixel((300, 560)) == (30, 90, 30)  # outside every box: untouched
    assert out.getpixel((850, 400))[0] > 180         # the new person is still placed in person_box


def test_remove_boxes_are_validated_like_the_person_box():
    assert cc.validate_remove_boxes(None, 1344, 768) == []
    assert cc.validate_remove_boxes([[400, 500, 200, 400]], 1344, 768) == [(400, 500, 200, 268)]
    with pytest.raises(cc.CompositeError) as e:
        cc.validate_remove_boxes([[400, 500, 10, 10]], 1344, 768)
    assert e.value.error_code == "remove_boxes_invalid" and "remove box" in e.value.message
    with pytest.raises(cc.CompositeError):
        cc.validate_remove_boxes([[0, 0, 40, 40]] * (cc.MAX_REMOVE_BOXES + 1), 1344, 768)


def test_worker_flip_mirrors_the_solo_render(tmp_path, monkeypatch):
    """The solo figure has a magenta stripe down its left side; with flip it must land on the right of the box."""
    from backend.tasks import generation_tasks as gt

    class _Marked(_Pipe):
        def generate_t2i(self, **kw):
            self.calls.append(("t2i", kw))
            w, h = kw["width"], kw["height"]
            img = Image.new("RGB", (w, h), (128, 128, 128))
            d = ImageDraw.Draw(img)
            d.rectangle((w // 4, 64, 3 * w // 4, h - 1), fill=(220, 20, 20))
            d.rectangle((w // 4, 64, w // 4 + 60, h - 1), fill=(230, 20, 220))  # left-side marker, still "person"
            path = os.path.join(kw["output_dir"], "solo_out.png")
            img.save(path)
            return ImageGenResult(output_path=path, width=w, height=h, seed_used=1, file_size_bytes=1)

    sides = {}
    for flip in (False, True):
        root = tmp_path / ("flip" if flip else "plain")
        root.mkdir()
        params, gen, _ = _worker_setup(root, monkeypatch, flip=flip, remove_existing=False)
        out = Image.open(gt._run_character_composite(_Marked(), gen, params).output_path).convert("RGB")
        marker = [x for x in range(600, 1100) if out.getpixel((x, 400))[2] > 180 and out.getpixel((x, 400))[0] > 180]
        assert marker, flip
        sides[flip] = sum(marker) / len(marker)
    centre = 700 + 300 / 2
    assert sides[False] < centre < sides[True]
