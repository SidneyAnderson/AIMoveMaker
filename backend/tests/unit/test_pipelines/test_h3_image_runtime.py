"""MiniMax-H3-Image runtime (IMG-05, C15-02): checkpoint checks, canvas math and the image pipeline routing.
No GPU: the runtime is replaced by a fake where it would load weights."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.engines import h3_image_runtime as rt_mod
from backend.engines.h3_image_runtime import (
    H3ImageUnavailable,
    canvas_size,
    checkpoints_from_settings,
    denoise_headroom_gb,
    text_encode_headroom_gb,
)


def _install(tmp_path: Path, *, image=True, h3=True, te=True, tr=True):
    image_dir = tmp_path / "MiniMax-H3-Image"
    h3_dir = tmp_path / "MiniMax-H3"
    conv = tmp_path / "converted"
    if image:
        image_dir.mkdir(parents=True)
        (image_dir / "modular_model_index.json").write_text('{"_class_name": "MiniMaxH3ImageModularPipeline"}')
    if h3:
        (h3_dir / "text_encoder").mkdir(parents=True)
        (h3_dir / "text_encoder" / "config.json").write_text("{}")
    for flag, name in ((te, "text_encoder-modelopt-nvfp4"), (tr, "image_transformer-modelopt-nvfp4")):
        if flag:
            (conv / name).mkdir(parents=True)
            (conv / name / "modelopt_nvfp4.pth").write_bytes(b"x")
    return str(image_dir), SimpleNamespace(H3_MODEL_DIR=str(h3_dir), H3_CONVERTED_DIR=str(conv))


def test_checkpoints_resolve_from_the_h3_folders(tmp_path):
    image_dir, settings = _install(tmp_path)
    ck = checkpoints_from_settings(image_dir, settings)
    assert ck.transformer_ckpt.endswith("image_transformer-modelopt-nvfp4/modelopt_nvfp4.pth")
    assert ck.text_encoder_ckpt.endswith("text_encoder-modelopt-nvfp4/modelopt_nvfp4.pth")  # H3's own encoder
    assert ck.h3_dir == settings.H3_MODEL_DIR


def test_a_missing_conversion_names_the_installer_step(tmp_path):
    image_dir, settings = _install(tmp_path, tr=False)
    with pytest.raises(H3ImageUnavailable) as exc:
        checkpoints_from_settings(image_dir, settings)
    assert str(exc.value).startswith("image_runtime_unavailable")
    assert "download_models.py --models h3-image" in str(exc.value)
    image_dir, settings = _install(tmp_path / "b", h3=False, te=False)
    msg = str(pytest.raises(H3ImageUnavailable, checkpoints_from_settings, image_dir, settings).value)
    assert "text encoder config" in msg and "NVFP4 text encoder" in msg


def test_bf16_reads_the_vendor_shards_and_needs_no_conversion(tmp_path):
    """December 15, 2026: bf16 is the app's H3-Image setting (the 4-bit stills looked washed out to the owner)."""
    image_dir, settings = _install(tmp_path, te=False, tr=False)
    settings.H3_IMAGE_TRANSFORMER_PRECISION = settings.H3_IMAGE_TEXT_ENCODER_PRECISION = "bf16"
    msg = str(pytest.raises(H3ImageUnavailable, checkpoints_from_settings, image_dir, settings).value)
    assert "bf16 H3-Image transformer shards" in msg and "bf16 text encoder shards" in msg
    (Path(image_dir) / "transformer_diffusers").mkdir()
    (Path(image_dir) / "transformer_diffusers" / "a.safetensors").write_bytes(b"x")
    (Path(settings.H3_MODEL_DIR) / "text_encoder" / "b.safetensors").write_bytes(b"x")
    ck = checkpoints_from_settings(image_dir, settings)
    assert ck.transformer_precision == "bf16" and ck.text_encoder_precision == "bf16"
    settings.H3_IMAGE_TRANSFORMER_PRECISION = "fp8"
    assert "precision must be one of" in str(pytest.raises(H3ImageUnavailable, checkpoints_from_settings,
                                                           image_dir, settings).value)


def test_the_app_default_is_bf16():
    from backend.config import Settings

    assert Settings.model_fields["H3_IMAGE_TRANSFORMER_PRECISION"].default == "bf16"
    assert Settings.model_fields["H3_IMAGE_TEXT_ENCODER_PRECISION"].default == "bf16"


def test_small_sizes_generate_on_the_vendor_minimum_canvas():
    # 1344x768 is generated at about 4 MP (the vendor default) and resized back by the pipeline.
    w, h = canvas_size(1344, 768)
    assert w % 32 == 0 and h % 32 == 0 and abs(w / h - 1344 / 768) < 0.03
    assert 0.98 < (w * h) / (2048 * 2048) < 1.02
    assert canvas_size(5472, 3072) == (5472, 3072)            # 16 MP is above the minimum: unchanged
    assert canvas_size(1344, 768, min_generation_area=1024) == (1344, 768)


def test_headroom_grows_with_canvas_area_and_references():
    assert denoise_headroom_gb(1344, 768) == pytest.approx(denoise_headroom_gb(2048, 2048), abs=0.1)  # ~4 MP
    assert denoise_headroom_gb(5472, 3072) > 3 * denoise_headroom_gb(2048, 2048)
    assert denoise_headroom_gb(2048, 2048, n_refs=1) > denoise_headroom_gb(2048, 2048)
    assert text_encode_headroom_gb(2) == text_encode_headroom_gb(0) + 4.0


class _FakeRuntime:
    instances: list = []

    def __init__(self, ckpts):
        self.ckpts, self.loads, self.renders, self.unloaded = ckpts, 0, [], False
        _FakeRuntime.instances.append(self)

    def load(self):
        self.loads += 1
        return 0.0

    def render(self, prompt, *, width, height, seed, references=None, min_generation_area=None):
        from PIL import Image

        self.renders.append({"prompt": prompt, "size": (width, height), "seed": seed, "refs": references})
        return rt_mod.ImageRenderOutput(image=Image.new("RGB", (width, height)), seconds=1.0, peak_reserved_gb=1.0,
                                        peak_allocated_gb=1.0, canvas=canvas_size(width, height),
                                        placements={"text_encoder": "gpu", "transformer": "gpu"})

    def unload(self):
        self.unloaded = True


@pytest.fixture
def h3_image_folder(tmp_path, monkeypatch):
    from backend import model_manager

    image_dir, settings = _install(tmp_path)
    monkeypatch.setattr(rt_mod, "H3ImageRuntime", _FakeRuntime)
    monkeypatch.setattr(rt_mod, "checkpoints_from_settings", lambda d, s=None: checkpoints_from_settings(d, settings))
    _FakeRuntime.instances = []
    mm = model_manager.get_model_manager()
    mm.release_all()
    yield image_dir
    mm.release_all()


def test_t2i_routes_to_the_runtime_and_keeps_it_for_the_next_candidate(h3_image_folder, tmp_path):
    from backend.pipelines.image import ImagePipeline

    pipe = ImagePipeline()
    a = pipe.generate_t2i(h3_image_folder, "a lighthouse at dusk", width=1344, height=768, steps=6, cfg_scale=1.0,
                          seed=7, seed_mode="fixed", output_dir=str(tmp_path / "out"))
    b = pipe.generate_t2i(h3_image_folder, "a lighthouse at dusk", width=1344, height=768, steps=6, cfg_scale=1.0,
                          seed=7, seed_mode="variation", variation_index=1, output_dir=str(tmp_path / "out"))
    assert len(_FakeRuntime.instances) == 1 and _FakeRuntime.instances[0].loads == 1
    renders = _FakeRuntime.instances[0].renders
    assert [r["seed"] for r in renders] == [7, 8] and renders[0]["refs"] is None
    assert (a.width, a.height, b.seed_used) == (1344, 768, 8) and Path(a.output_path).is_file()
    assert "transformer: gpu" in pipe.placement
    pipe.unload()
    assert _FakeRuntime.instances[0].unloaded


def test_i2i_sends_the_source_as_picture_1(h3_image_folder, tmp_path):
    from PIL import Image

    from backend.pipelines.image import ImagePipeline

    src = tmp_path / "src.png"
    Image.new("RGB", (640, 360)).save(src)
    out = ImagePipeline().generate_i2i(h3_image_folder, "make <Picture 1> rainy", str(src), seed=3,
                                       seed_mode="fixed", output_dir=str(tmp_path / "out"))
    render = _FakeRuntime.instances[0].renders[0]
    assert render["size"] == (640, 360) and len(render["refs"]) == 1 and (out.width, out.height) == (640, 360)


def test_a_lora_request_fails_the_job_instead_of_rendering_without_it(h3_image_folder, tmp_path):
    from backend.pipelines.image import ImagePipeline, LoraLoadFailed

    with pytest.raises(LoraLoadFailed):
        ImagePipeline().generate_t2i(h3_image_folder, "x", width=1344, height=768, seed=1, seed_mode="fixed",
                                     lora_stack=[{"name": "Sierra", "storage_path": "/l.safetensors"}],
                                     output_dir=str(tmp_path))
    assert _FakeRuntime.instances == []  # nothing was loaded


def test_lean_encode_patches_the_image_encoder_too(monkeypatch):
    import sys
    import types

    from backend.engines import h3_runtime

    pkgs = {}
    for name in ("minimax_h3", "minimax_h3_image"):
        mod = types.ModuleType(f"diffusers.modular_pipelines.{name}.encoders")
        mod.get_qwen3vl_prompt_embeds = lambda *a, **k: "stock"
        pkgs[name] = mod
        monkeypatch.setitem(sys.modules, f"diffusers.modular_pipelines.{name}.encoders", mod)
    monkeypatch.setenv("MM_H3_LEAN_ENCODE", "1")
    assert h3_runtime.install_lean_prompt_embeds() is True
    for mod in pkgs.values():
        assert mod.get_qwen3vl_prompt_embeds is h3_runtime.lean_qwen3vl_prompt_embeds


def test_the_h3_image_face_pass_sends_crop_and_portrait_and_pastes_only_the_face(tmp_path):
    from PIL import Image

    from backend.pipelines.image import ImageGenResult
    from backend.tasks.generation_tasks import _run_face_pass

    still, portrait = tmp_path / "still.png", tmp_path / "portrait.png"
    Image.new("RGB", (1344, 768), (10, 10, 10)).save(still)
    Image.new("RGB", (512, 512), (200, 0, 0)).save(portrait)
    seen = {}

    class _Pipe:
        def h3_image_render(self, model_path, prompt, *, width, height, seed, lora_stack, output_dir, references):
            seen.update(model_path=model_path, prompt=prompt, size=(width, height), seed=seed, refs=references)
            out = tmp_path / "edited.png"
            Image.new("RGB", (width, height), (250, 250, 250)).save(out)
            return ImageGenResult(output_path=str(out), width=width, height=height, seed_used=seed,
                                  file_size_bytes=out.stat().st_size)

        def generate_inpaint(self, **kw):  # route B must not run
            raise AssertionError("route H ran the FLUX inpaint")

    params = {"face_route": "h3_image", "source_image_path": str(still), "portrait_image_path": str(portrait),
              "face_box": [600, 200, 40, 48], "seed": 7}
    gen = {"model_path": "/m/MiniMax-H3-Image", "positive_prompt": "<Picture 1> ... <Picture 2>",
           "output_dir": str(tmp_path)}
    result = _run_face_pass(_Pipe(), gen, params)
    assert seen["size"] == (1024, 1024) and seen["seed"] == 7 and len(seen["refs"]) == 2
    assert seen["refs"][1].size == (512, 512)
    out = Image.open(result.output_path)
    assert out.size == (1344, 768)
    assert out.getpixel((620, 224)) != (10, 10, 10)  # the face changed
    assert out.getpixel((50, 700)) == (10, 10, 10)  # the rest of the still did not


class _FakeParam:
    def __init__(self, n):
        self.n = n

    def numel(self):
        return self.n

    def element_size(self):
        return 2


class _FakeVae:
    """1 GiB of bf16 'weights'; records every move and call in order."""

    def __init__(self, log):
        self.log = log
        self.device = "cpu"

    def parameters(self):
        return [_FakeParam(2**29)]

    def decode(self, z, return_dict=True):
        self.log.append(f"decode on {self.device}")
        return z

    def encode(self, x, return_dict=True):
        self.log.append(f"encode on {self.device}")
        return x


def _wrap_vae(vae, log, free, placed=None, headroom=None, ready=None, module=None):
    def to_card(m):
        m.device = "cuda"
        log.append("to card")

        def restore():
            m.device = "cpu"
            log.append("back to RAM")
        return restore

    extra = {} if headroom is None else {"headroom_gb": headroom}
    (module or rt_mod).install_resident_vae_calls(
        vae, free_gb=lambda: free, to_card=to_card, ready=ready,
        remove_offload=lambda m: log.append("hooks off"), apply_offload=lambda m: log.append("hooks on"),
        record=(lambda name, how: placed.append((name, how))) if placed is not None else None, **extra)
    return vae


def test_the_vae_decodes_on_the_card_when_there_is_room():
    """December 16, 2026: streamed per 256-pixel tile, a 16 MP decode took about 250 s on the CPU; resident, 7.3 s."""
    log, placed = [], []
    vae = _FakeVae(log)
    _wrap_vae(vae, log, free=4.0, placed=placed)
    assert vae.decode("z", return_dict=False) == "z"
    assert log == ["hooks off", "to card", "decode on cuda", "back to RAM", "hooks on"]
    assert placed == [("decode", "resident")]
    log.clear()
    vae.encode("x")
    assert log == ["hooks off", "to card", "encode on cuda", "back to RAM", "hooks on"]


def test_the_vae_streams_when_the_card_is_short():
    log, placed = [], []
    vae = _FakeVae(log)
    _wrap_vae(vae, log, free=1.0 + rt_mod.VAE_CALL_HEADROOM_GB - 0.1, placed=placed)   # 1 GiB of weights
    vae.decode("z")
    assert log == ["decode on cpu"] and placed == [("decode", "streamed")]


def test_the_vae_goes_back_to_ram_with_its_hooks_after_a_failed_call():
    log = []
    vae = _FakeVae(log)

    def boom(*a, **k):
        log.append(f"decode failed on {vae.device}")
        raise RuntimeError("out of memory")

    vae.decode = boom
    _wrap_vae(vae, log, free=4.0)
    with pytest.raises(RuntimeError):
        vae.decode("z")
    assert log == ["hooks off", "to card", "decode failed on cuda", "back to RAM", "hooks on"]


def test_every_vae_call_waits_for_the_pinned_weights_first():
    log = []
    vae = _FakeVae(log)
    _wrap_vae(vae, log, free=0.0, ready=lambda: log.append("ready"))
    vae.decode("z")
    vae.encode("x")
    assert log == ["ready", "decode on cpu", "ready", "encode on cpu"]


def test_pinning_runs_in_the_background_and_hands_over_once():
    """December 16, 2026: pinning the 5.57 GB video VAE at load added about 13 s; it now overlaps the encode and
    denoise."""
    import threading

    from backend.engines import h3_runtime

    gate = threading.Event()
    calls = []

    def work():
        gate.wait(5)
        calls.append(threading.current_thread().name)
        return ["pinned a", "pinned b"]

    wait, state = h3_runtime.pin_in_background(work)
    assert calls == []                     # the caller was not held up
    gate.set()
    assert wait() == ["pinned a", "pinned b"]
    assert set(calls) == {"vae-pin"} and state["error"] is None and state["seconds"] is not None
    assert wait() is None                  # handed over once


def test_a_pinning_failure_leaves_the_vae_streaming():
    from backend.engines import h3_runtime

    def work():
        raise RuntimeError("cudaHostRegister failed")

    wait, state = h3_runtime.pin_in_background(work)
    assert wait() is None and "cudaHostRegister" in state["error"]


def test_pinned_copies_share_one_buffer_and_keep_the_values(monkeypatch):
    import torch

    from backend.engines import h3_runtime

    registered = []
    monkeypatch.setattr(h3_runtime, "_host_register", lambda buf: registered.append(buf.numel()) or True)
    a, b = torch.arange(6, dtype=torch.bfloat16).view(2, 3), torch.ones(5, dtype=torch.float32)
    va, vb = h3_runtime.pinned_copies([a, b])
    assert torch.equal(va, a) and torch.equal(vb, b) and va.dtype == a.dtype and vb.shape == b.shape
    assert va.untyped_storage().data_ptr() == vb.untyped_storage().data_ptr()   # one buffer
    assert registered == [512 + 20]                                             # one registration, exact size
    monkeypatch.setattr(h3_runtime, "_host_register", lambda buf: False)
    with pytest.raises(RuntimeError):
        h3_runtime.pinned_copies([a])


def test_the_video_vae_needs_more_room_than_the_image_vae():
    """The H3 video VAE (5.57 GB) peaked 1.57 GB above its weights for a 121-frame shot; it plans 3 GB of headroom."""
    from backend.engines import h3_runtime

    assert h3_runtime.VIDEO_VAE_CALL_HEADROOM_GB >= 2 * 1.57 / 1.0737   # twice the measured GB, in GiB
    log, placed = [], []
    vae = _FakeVae(log)                                          # 1 GiB of weights
    _wrap_vae(vae, log, free=1.0 + h3_runtime.VIDEO_VAE_CALL_HEADROOM_GB - 0.1, placed=placed,
             headroom=h3_runtime.VIDEO_VAE_CALL_HEADROOM_GB, module=h3_runtime)
    vae.decode("z")
    assert placed == [("decode", "streamed")] and log == ["decode on cpu"]


def _streamer(gb):
    return SimpleNamespace(files=SimpleNamespace(read_bytes=int(gb * 1024**3), read_s=gb / 10), release=lambda: None)


def _render_with_fakes(monkeypatch, *, te_stream=None, tr_stream=None, placements=None):
    """H3ImageRuntime.render with the model manager, progress hooks and pipeline replaced by fakes. Returns the
    stage rows the job would save as route_trace["stages"], and the runtime."""
    from contextlib import contextmanager

    import torch

    from backend import model_manager
    from backend.services import job_progress

    rows = []

    @contextmanager
    def stage(name, sizes_gb=None, *, check_gpu=True, release_after=True):
        row = {"stage": name}
        try:
            yield row
        finally:
            rows.append(row)

    monkeypatch.setattr(model_manager, "get_model_manager",
                        lambda: SimpleNamespace(log=SimpleNamespace(stages=rows), stage=stage))
    monkeypatch.setattr(job_progress, "report_stage", lambda *a, **k: None)
    monkeypatch.setattr(job_progress, "hook_current_steps", lambda *a, **k: None)
    monkeypatch.setattr(torch.cuda, "synchronize", lambda *a, **k: None)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda *a, **k: None)

    rt = rt_mod.H3ImageRuntime.__new__(rt_mod.H3ImageRuntime)
    rt.pipe = SimpleNamespace(text_encoder=None)
    rt.placements = dict(placements or {})
    rt._te_stream = rt._tr_stream = None
    rt._release_transformer = lambda: None

    def ensure_te(headroom_gb):
        rt._te_stream = te_stream
        rt.placements["text_encoder"] = "split" if te_stream else "gpu"

    def load_tr(headroom_gb):
        rt._tr_stream = tr_stream
        rt.placements["transformer"] = "split" if tr_stream else "gpu"

    calls = []

    def sub_pipeline(keep, workflow):
        calls.append(workflow)
        blocks = SimpleNamespace(sub_blocks={})
        if len(calls) == 1:
            return (lambda **kw: {}), blocks
        return (lambda **kw: ["image"]), blocks

    rt._ensure_text_encoder, rt._load_transformer, rt._sub_pipeline = ensure_te, load_tr, sub_pipeline
    rt.render("a harbour", width=1344, height=768, seed=1213)
    return {r["stage"]: r for r in rows}, rt


def test_the_job_saves_each_streamed_read_with_its_stage(monkeypatch):
    rows, rt = _render_with_fakes(monkeypatch, te_stream=_streamer(26.8), tr_stream=_streamer(43.2))
    assert rows["h3_image_text_encode"]["reads"] == "26.8 GB read in 2.7 s, 10.00 GB/s"
    assert rows["h3_image_denoise_decode"]["reads"] == "43.2 GB read in 4.3 s, 10.00 GB/s"
    assert rt.placements["transformer_reads"] == rows["h3_image_denoise_decode"]["reads"]


def test_a_render_that_streams_nothing_drops_the_last_renders_reads(monkeypatch):
    stale = {"text_encoder_reads": "1.0 GB read in 1.0 s, 1.00 GB/s", "transformer_reads": "1.0 GB read in 1.0 s"}
    rows, rt = _render_with_fakes(monkeypatch, placements=stale)
    assert "reads" not in rows["h3_image_text_encode"] and "reads" not in rows["h3_image_denoise_decode"]
    assert "text_encoder_reads" not in rt.placements and "transformer_reads" not in rt.placements
