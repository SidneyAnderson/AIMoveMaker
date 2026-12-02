"""RelayVSR upscaler: pass planning from the measured limits, tiling and seam blending, and the worker routes
(v1.4 EDIT-05, PREVIEW-05). A fake LightX2V runner stands in for the model: it doubles the input with ffmpeg."""
import subprocess

import numpy as np
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.engines import media, relayvsr
from backend.engines.upscale_tiles import plan_tiles
from backend.models.asset import Asset
from backend.models.job import Job
from backend.models.video_clip import VideoClip
from backend.pipelines.adapters import RoutingError
from backend.tasks.h3_tasks import execute_job
from backend.tests.integration.test_routers.test_phase3_operations import _clip, _err, _setup
from backend.tests.unit.test_services.test_media_and_worker import make_clip

pytestmark = pytest.mark.skipif(not media.available(), reason="ffmpeg not installed")


def fake_lightx2v(calls: list):
    """Stands in for `python -m lightx2v.infer`: a plain 2x resize of --video_path into --save_result_path."""
    def run(args, env):
        src, out = args[args.index("--video_path") + 1], args[args.index("--save_result_path") + 1]
        calls.append(media.probe(src))
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", src, "-vf", "scale=iw*2:ih*2:flags=lanczos",
                            "-c:v", "libx264", "-crf", "8", "-pix_fmt", "yuv420p", "-c:a", "copy", out],
                           capture_output=True, text=True)
        return subprocess.CompletedProcess(args, r.returncode, "", r.stderr)
    return run


def test_plan_follows_the_measured_limits():
    one = relayvsr.plan(1024, 576, target_h=1152)
    assert [(p.src, p.out, p.tiles) for p in one.passes] == [((1024, 576), (2048, 1152), 1)]
    four_k = relayvsr.plan(1024, 576, target_h=2160)
    assert [p.tiles for p in four_k.passes] == [1, 1] and four_k.final == (3840, 2160)   # 4K: two passes, one piece
    eight_k = relayvsr.plan(1024, 576, target_h=4320)
    assert [p.tiles for p in eight_k.passes] == [1, 1, 9] and eight_k.final == (7680, 4320)  # 8K: third pass in tiles
    assert relayvsr.plan(1024, 576, factor=2).final == (2048, 1152)
    tiles = plan_tiles(4096, 2304, *relayvsr.TILE_MAX)
    assert len(tiles) == 9 and (tiles[0].w, tiles[0].h) == (1472, 896)        # the grid that ran at 19.1 GB per tile
    assert tiles[-1].x + tiles[-1].w == 4096 and tiles[-1].y + tiles[-1].h == 2304
    for bad in (dict(target_h=576), dict(target_h=400)):
        with pytest.raises(RoutingError) as exc:
            relayvsr.plan(1024, 576, **bad)
        assert exc.value.error_code == "profile_limit_violation"
    with pytest.raises(RoutingError):
        relayvsr.plan(320, 180, target_h=4320)                                # more than three passes


def _frame(path, n=10, size=None):
    vf = f"select=eq(n\\,{n})" + (f",scale={size[0]}:{size[1]}:flags=lanczos" if size else "")
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vf", vf, "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "gray", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).astype(np.float32)


def test_upscale_passes_tiles_and_exact_size(tmp_path, monkeypatch):
    src = make_clip(tmp_path / "src.mp4", seconds=1.0, size="640x360")
    calls: list = []
    info = relayvsr.upscale(src, str(tmp_path / "out/two_pass.mp4"), target_h=1080, runner=fake_lightx2v(calls))
    p = media.probe(str(tmp_path / "out/two_pass.mp4"))
    assert (p.width, p.height, p.has_audio) == (1920, 1080, True) and abs(p.frames - 24) <= 1
    assert info["tool"] == "relayvsr_x2" and info["model_runs"] == 2 and info["codec"] == "h264"
    assert [(c.width, c.height) for c in calls] == [(640, 360), (1280, 720)]
    assert not list((tmp_path / "out").glob("relayvsr_*"))                      # work files are cleaned up

    # Force tiling: with small limits a 640x360 input is cut into four overlapping tiles and blended back
    monkeypatch.setattr(relayvsr, "SINGLE_PIECE_MAX", (320, 180))
    monkeypatch.setattr(relayvsr, "TILE_MAX", (384, 256))
    calls.clear()
    info = relayvsr.upscale(src, str(tmp_path / "out/tiled.mp4"), factor=2, runner=fake_lightx2v(calls))
    assert info["passes"] == [{"in": "640x360", "out": "1280x720", "tiles": 4}] and info["model_runs"] == 4
    assert {(c.width, c.height) for c in calls} == {(384, 256)}
    tiled = media.probe(str(tmp_path / "out/tiled.mp4"))
    assert (tiled.width, tiled.height, tiled.has_audio) == (1280, 720, True)
    # Blending is correct when the stitched frame matches a plain 2x of the whole frame (no seams, no shifts)
    reference = _frame(src, size=(1280, 720))
    assert float(np.abs(_frame(str(tmp_path / "out/tiled.mp4")) - reference).mean()) < 3.0

    def failing(args, env):
        return subprocess.CompletedProcess(args, 1, "", "RuntimeError: CUDA driver error: out of memory")
    with pytest.raises(RoutingError) as exc:
        relayvsr.upscale(src, str(tmp_path / "out/x.mp4"), factor=2, runner=failing)
    assert exc.value.error_code == "insufficient_vram"


@pytest.mark.asyncio
async def test_stage2_and_spatial_upscale_use_relayvsr(client, db_session, test_engine, h3_profile, tmp_path,
                                                       monkeypatch, dispatched):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    video = make_clip(tmp_path / "shot.mp4", seconds=1.0, size="640x360")
    a = Asset(project_id=env.pid, type="video", subtype="clip", storage_path=video, mime_type="video/mp4",
              file_size_bytes=1, width=640, height=360)
    db_session.add(a)
    await db_session.commit()
    clip = await _clip(client, env, core_operation="generate_shot", positive_prompt="x")
    row = await db_session.get(VideoClip, clip["id"])
    row.output_asset_id = a.id
    await db_session.commit()
    base = f"/api/projects/{env.pid}/videoclips/{clip['id']}"

    # The UI can ask which upscaler a job will use before it queues one (B11-05)
    status = (await client.get(f"/api/projects/{env.pid}/upscaler")).json()
    assert status["available"] is False and status["tool"] == "ffmpeg_lanczos" and "UPSCALER_MODEL_DIR" in status["reason"]
    assert status["max_factor"] == 8 and status["max_output"] == "7680x4320"
    weights = tmp_path / "relayvsr"
    weights.mkdir()
    for name in ("wan_x2.safetensors", "flash_x2.safetensors"):
        (weights / name).write_bytes(b"x")
    monkeypatch.setattr(relayvsr, "lightx2v_dir", lambda: tmp_path)
    monkeypatch.setattr(relayvsr, "upscaler_python", lambda: tmp_path / "python")
    from backend.config import get_settings
    monkeypatch.setattr(get_settings(), "UPSCALER_MODEL_DIR", str(weights))
    status = (await client.get(f"/api/projects/{env.pid}/upscaler")).json()
    assert status == {**status, "available": True, "tool": "relayvsr_x2", "reason": None}
    monkeypatch.setattr(get_settings(), "UPSCALER_MODEL_DIR", "")

    # Not installed here: Stage-2 still needs the explicit lanczos fallback (unchanged behaviour)
    resp = await client.post(f"{base}/upscale-latent", json={})
    assert resp.status_code == 409 and _err(resp) == "missing_model_piece"

    # Spatial upscale plans before queueing and refuses targets it cannot reach
    resp = await client.post(f"{base}/spatial-upscale", json={"target_h": 4320})
    assert resp.status_code == 422 and _err(resp) == "profile_limit_violation"   # 12x from 360p
    resp = await client.post(f"{base}/spatial-upscale", json={"target_h": 1440})
    assert resp.status_code == 202, resp.text
    opts = dispatched[-1]["args"][3]["options"]
    assert opts["upscale_target_h"] == 1440 and [p["tiles"] for p in opts["plan"]["passes"]] == [1, 1]

    calls: list = []
    with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
        out = execute_job(s, *dispatched[-1]["args"], upscale_runner=fake_lightx2v(calls))
    assert out["status"] == "done" and len(calls) == 2
    job = (await db_session.execute(select(Job).where(Job.id == dispatched[-1]["args"][0]))).scalar_one()
    await db_session.refresh(job)
    up = job.route_trace["metrics"]["upscale"]
    assert up["tool"] == "relayvsr_x2" and up["final"] == "2560x1440" and "fallback_reason" not in up
    await db_session.refresh(row)
    result = await db_session.get(Asset, row.output_asset_id)
    assert (result.subtype, result.width, result.height) == ("upscaled", 2560, 1440)

    # Asking for the plain resize is honoured and labeled
    resp = await client.post(f"{base}/spatial-upscale", json={"target_h": 2160, "model_id": "lanczos"})
    assert resp.status_code == 202 and dispatched[-1]["args"][3]["options"]["upscaler"] == "lanczos"
    with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
        execute_job(s, *dispatched[-1]["args"], upscale_runner=fake_lightx2v(calls))
    job = (await db_session.execute(select(Job).where(Job.id == dispatched[-1]["args"][0]))).scalar_one()
    await db_session.refresh(job)
    assert job.route_trace["metrics"]["upscale"]["tool"] == "ffmpeg_lanczos"
    assert job.route_trace["metrics"]["upscale"]["fallback_reason"] == "lanczos was requested"

    # Stage-2 on a second shot: RelayVSR does the work and the output is exactly the Stage-2 size (PREVIEW-05)
    b = Asset(project_id=env.pid, type="video", subtype="clip", storage_path=video, mime_type="video/mp4",
              file_size_bytes=1, width=640, height=360)
    db_session.add(b)
    await db_session.commit()
    second = await _clip(client, env, core_operation="generate_shot", positive_prompt="y", start_ms=6000,
                         end_ms=11167)
    row2 = await db_session.get(VideoClip, second["id"])
    row2.output_asset_id = b.id
    await db_session.commit()
    resp = await client.post(f"/api/projects/{env.pid}/videoclips/{second['id']}/upscale-latent",
                             json={"spatial_fallback": True})
    assert resp.status_code == 202, resp.text
    calls.clear()
    with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
        assert execute_job(s, *dispatched[-1]["args"], upscale_runner=fake_lightx2v(calls))["status"] == "done"
    job = (await db_session.execute(select(Job).where(Job.id == dispatched[-1]["args"][0]))).scalar_one()
    await db_session.refresh(job)
    assert job.route_trace["metrics"]["stage2"] == {"route": "spatial_upscaler", "tool": "relayvsr_x2",
                                                    "size": "1600x900", "latent_upscaler": False}
    await db_session.refresh(row2)
    staged = await db_session.get(Asset, row2.output_asset_id)
    assert (staged.subtype, staged.width, staged.height) == ("upscaled", 1600, 900) and len(calls) == 2
