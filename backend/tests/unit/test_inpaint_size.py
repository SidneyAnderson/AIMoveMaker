"""Inpaint keeps the still's size and its unmasked pixels (NaughtyList run, December 7, 2026: FluxInpaintPipeline
rendered its default 1024x1024 because no size was passed)."""
from PIL import Image

from backend.pipelines.image import inpaint_size, keep_unmasked


def test_inpaint_renders_at_the_stills_size():
    assert inpaint_size((1344, 768)) == (1344, 768)
    assert inpaint_size((1350, 770)) == (1344, 768)


def test_unmasked_pixels_come_from_the_source():
    source = Image.new("RGB", (1344, 768), (10, 20, 30))
    mask = Image.new("L", (1344, 768), 0)
    mask.paste(255, (600, 300, 800, 500))
    edited = Image.new("RGB", (1024, 1024), (200, 100, 50))  # a squashed render
    out = keep_unmasked(source, mask, edited)
    assert out.size == (1344, 768)
    assert out.getpixel((10, 10)) == (10, 20, 30)
    assert out.getpixel((700, 400)) == (200, 100, 50)
