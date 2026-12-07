"""Face detail pass geometry (v1.6 C5 route B, wired December 7, 2026 for the NaughtyList group still)."""
import pytest
from PIL import Image

from backend.face_detail import (FACE_PASS_MARGIN, FacePassError, crop_face, face_pass_mask, paste_face,
                                 validate_face_box)


def test_small_face_is_cropped_to_1024_and_pasted_back_in_place():
    still = Image.new("RGB", (1344, 768), (20, 30, 40))
    box = (600, 200, 40, 48)
    crop, dest = crop_face(still, box, margin=FACE_PASS_MARGIN)
    assert crop.size == (1024, 1024)
    x, y, w, h = dest
    assert x <= 600 and y <= 200 and x + w >= 640 and y + h >= 248
    mask = face_pass_mask(box, dest, crop.size)
    # the face centre is redrawn, the crop corners are not
    assert mask.getpixel((int((620 - x) * 1024 / w), int((224 - y) * 1024 / h))) == 255
    assert mask.getpixel((2, 2)) == 0
    edited = Image.new("RGB", (1024, 1024), (200, 150, 100))
    out = paste_face(still, edited, dest, mask)
    assert out.size == (1344, 768)
    assert out.getpixel((620, 224)) == (200, 150, 100)
    assert out.getpixel((x + 1, y + 1)) == (20, 30, 40)
    assert out.getpixel((10, 10)) == (20, 30, 40)


def test_face_box_validation():
    assert validate_face_box([10, 10, 40, 40], 1344, 768) == (10, 10, 40, 40)
    for bad in ([1330, 10, 40, 40], [10, 10, 4, 40], [-1, 0, 20, 20], ["a", 1, 2, 3], [1, 2, 3]):
        with pytest.raises(FacePassError):
            validate_face_box(bad, 1344, 768)
