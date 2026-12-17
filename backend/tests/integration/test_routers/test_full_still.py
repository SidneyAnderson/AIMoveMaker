"""A still rendered above the project canvas keeps its full render beside the canvas cut (December 17, 2026).

H3-Image renders 5472x3072 (16 MP) for a 1344x768 canvas; before this, the cut overwrote the render and the 16 MP
picture was lost.
"""
import os
from types import SimpleNamespace

import pytest
from PIL import Image

from backend.config import get_settings
from backend.models.asset import Asset
from backend.tests.integration.test_routers.test_p0_single_user_shots import _project

RESIZE = {"canvas_width": 1344, "canvas_height": 768}


def _render(path, size=(5472, 3072)):
    Image.new("RGB", size, (90, 120, 150)).save(path)
    return SimpleNamespace(output_path=str(path), width=size[0], height=size[1],
                           file_size_bytes=os.path.getsize(path))


def test_the_cut_keeps_the_full_render_beside_it(tmp_path):
    from backend.tasks.generation_tasks import _fit_still_to_canvas

    result = _fit_still_to_canvas(_render(tmp_path / "still_1.png"), {"resize": RESIZE})
    assert (result.width, result.height) == (1344, 768)
    assert Image.open(result.output_path).size == (1344, 768)
    full = tmp_path / "still_1_full.png"
    assert Image.open(full).size == (5472, 3072)
    assert result.full_render == {"file": "still_1_full.png", "width": 5472, "height": 3072,
                                  "file_size_bytes": os.path.getsize(full)}


def test_keep_full_stills_off_keeps_only_the_cut(tmp_path, monkeypatch):
    from backend.tasks import generation_tasks

    monkeypatch.setattr(generation_tasks.SETTINGS, "KEEP_FULL_STILLS", False)
    result = generation_tasks._fit_still_to_canvas(_render(tmp_path / "still_2.png"), {"resize": RESIZE})
    assert Image.open(result.output_path).size == (1344, 768)
    assert not (tmp_path / "still_2_full.png").exists() and not hasattr(result, "full_render")


def test_a_still_at_the_canvas_size_is_left_alone(tmp_path):
    from backend.tasks.generation_tasks import _fit_still_to_canvas

    result = _fit_still_to_canvas(_render(tmp_path / "still_3.png", (1344, 768)), {"resize": RESIZE})
    assert not hasattr(result, "full_render") and not (tmp_path / "still_3_full.png").exists()


@pytest.mark.asyncio
async def test_the_full_render_opens_and_goes_with_its_still(client, db_session, h3_profile, tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "MM_SINGLE_USER", True)
    env = await _project(client, db_session, h3_profile, tmp_path, monkeypatch, seed=False)
    folder = tmp_path / "storage" / "outputs" / env.pid / "images"
    folder.mkdir(parents=True)
    _render(folder / "still_9_full.png")
    _render(folder / "still_9.png", (1344, 768))
    still = Asset(project_id=env.pid, type="image", subtype="still", storage_path=str(folder / "still_9.png"),
                  mime_type="image/png", file_size_bytes=1, width=1344, height=768,
                  lineage={"full_render": {"file": "still_9_full.png", "width": 5472, "height": 3072}})
    plain = Asset(project_id=env.pid, type="image", subtype="still", storage_path=str(folder / "still_9.png"),
                  mime_type="image/png", file_size_bytes=1)
    sneaky = Asset(project_id=env.pid, type="image", subtype="still", storage_path=str(folder / "still_9.png"),
                   mime_type="image/png", file_size_bytes=1, lineage={"full_render": {"file": "../../x.png"}})
    db_session.add_all([still, plain, sneaky])
    await db_session.commit()

    full = await client.get(f"/api/projects/{env.pid}/assets/{still.id}/full")
    assert full.status_code == 200 and full.headers["content-disposition"].startswith("inline")
    assert full.headers["content-type"] == "image/png"
    from io import BytesIO

    assert Image.open(BytesIO(full.content)).size == (5472, 3072)
    assert (await client.get(f"/api/projects/{env.pid}/assets/{plain.id}/full")).status_code == 404
    assert (await client.get(f"/api/projects/{env.pid}/assets/{sneaky.id}/full")).status_code == 404
    other = await _project(client, db_session, h3_profile, tmp_path / "o", monkeypatch, seed=False)
    assert (await client.get(f"/api/projects/{other.pid}/assets/{still.id}/full")).status_code == 404

    monkeypatch.setattr(get_settings(), "STORAGE_BASE_PATH", str(tmp_path / "storage"))
    assert (await client.delete(f"/api/projects/{env.pid}/assets/{still.id}")).status_code == 204
    assert not (folder / "still_9_full.png").exists() and not (folder / "still_9.png").exists()
