"""Outpaint as a zoom out (December 19, 2026): the still shrinks inside its own frame, so the size stays on the model's
whitelist, and the new margin is one full-strength inpaint."""
import pytest
from PIL import Image

from backend.pipelines import image as img
from backend.pipelines.image import ImageGenResult, ImagePipeline, outpaint_canvas, outpaint_layout


def test_layout_leaves_the_margin_on_the_named_side_and_centres_the_other_axis():
    up = outpaint_layout((1344, 768), "up", 192)
    assert (up["width"], up["height"], up["x"], up["y"]) == (1008, 576, 168, 192)
    down = outpaint_layout((1344, 768), "down", 192)
    assert (down["x"], down["y"]) == (168, 0)
    left = outpaint_layout((1344, 768), "left", 336)
    assert (left["width"], left["height"], left["x"], left["y"]) == (1008, 576, 336, 96)
    every = outpaint_layout((1344, 768), "all", 96)
    assert (every["width"], every["height"], every["x"], every["y"]) == (1008, 576, 168, 96)


def test_layout_refuses_a_margin_that_is_too_small_or_shrinks_the_still_below_half():
    for direction, amount in (("up", 8), ("up", 500), ("all", 300)):
        with pytest.raises(ValueError):
            outpaint_layout((1344, 768), direction, amount)
    with pytest.raises(ValueError):
        outpaint_layout((1344, 768), "top", 192)  # the API maps the canvas editor's words; the pipeline does not


def test_canvas_keeps_the_size_and_masks_the_margin_plus_a_seam():
    src = Image.new("RGB", (1344, 768), (200, 30, 30))
    canvas, mask = outpaint_canvas(src, "up", 192)
    assert canvas.size == mask.size == (1344, 768)
    assert mask.getpixel((672, 100)) == 255                       # the new headroom is painted
    assert mask.getpixel((100, 600)) == 255                       # so are the side margins the shrink leaves
    assert mask.getpixel((672, 192 + img.OUTPAINT_SEAM_PX - 2)) == 255   # the seam reaches into the still
    assert mask.getpixel((672, 500)) == 0 and mask.getpixel((672, 767)) == 0  # the still itself is kept
    assert canvas.getpixel((672, 500)) == (200, 30, 30)


def test_generate_outpaint_is_a_full_strength_inpaint_at_the_stills_size(tmp_path, monkeypatch):
    src = tmp_path / "still.png"
    Image.new("RGB", (1344, 768), (10, 20, 30)).save(src)
    seen = {}

    def fake_inpaint(self, **kw):
        seen.update(kw)
        seen["canvas_size"] = Image.open(kw["source_image_path"]).size
        seen["mask_top"] = Image.open(kw["mask_image_path"]).convert("L").getpixel((672, 50))
        out = tmp_path / "out.png"
        Image.open(kw["source_image_path"]).save(out)
        return ImageGenResult(output_path=str(out), width=1344, height=768, seed_used=1, file_size_bytes=1)

    monkeypatch.setattr(ImagePipeline, "generate_inpaint", fake_inpaint)
    result = ImagePipeline().generate_outpaint(
        model_path="/flux", positive_prompt="SIERRA, her face", source_image_path=str(src), expand_direction="up",
        expand_amount=192, lora_stack=[{"name": "SIERRA"}], output_dir=str(tmp_path), seed=7, seed_mode="fixed")
    assert (result.width, result.height) == (1344, 768)
    assert seen["denoise_strength"] == 1.0 and seen["canvas_size"] == (1344, 768) and seen["mask_top"] == 255
    assert seen["lora_stack"] == [{"name": "SIERRA"}] and seen["positive_prompt"] == "SIERRA, her face"
    assert not list(tmp_path.glob("outpaint-*.png"))  # the canvas and mask are working files
