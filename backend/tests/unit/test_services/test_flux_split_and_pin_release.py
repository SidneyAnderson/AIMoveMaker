"""December 19, 2026: pinned RAM is unregistered before it is freed, a failed pin no longer fails the job, and FLUX
stills stream part of the transformer when the card is short instead of failing insufficient_memory."""
import types

import pytest

torch = pytest.importorskip("torch")

from backend.engines import h3_runtime  # noqa: E402
from backend.model_manager import GIB, InsufficientMemory  # noqa: E402
from backend.pipelines import image  # noqa: E402

DEC19 = {"transformer": 22.17, "vae": 0.16}   # FLUX.1 Dev denoiser sizes (GiB) from the failed jobs


class _Cudart:
    def __init__(self, register_result=0):
        self.register_result = register_result
        self.registered, self.unregistered = [], []

    def cudaHostRegister(self, ptr, nbytes, flags):
        self.registered.append((ptr, nbytes))
        return self.register_result

    def cudaHostUnregister(self, ptr):
        self.unregistered.append(ptr)
        return 0


@pytest.fixture
def cudart(monkeypatch):
    fake = _Cudart()
    monkeypatch.setattr(torch.cuda, "cudart", lambda: fake)
    monkeypatch.setattr(torch.cuda, "synchronize", lambda *a, **k: None)
    return fake


def test_release_pinned_unregisters_the_vae_buffer_before_it_is_freed(cudart):
    owner = torch.nn.Linear(4, 4)
    views = h3_runtime.pinned_copies([owner.weight.data, owner.bias.data], owner=owner)
    buf_ptr = views[0].untyped_storage().data_ptr()
    assert len(cudart.registered) == 1 and owner._aimm_pinned_bufs
    h3_runtime._release_module(owner)
    assert cudart.unregistered == [buf_ptr]
    assert "_aimm_pinned_bufs" not in owner.__dict__
    assert owner.weight.numel() == 0                  # the weights are released after the unregister


def test_release_pinned_waits_for_a_pin_still_running(cudart):
    owner = torch.nn.Linear(2, 2)
    order = []

    def wait():
        order.append("wait")
        h3_runtime.pinned_copies([owner.weight.data], owner=owner)   # the background pin finishing late
        order.append("pinned")

    owner._aimm_pin_wait = wait
    h3_runtime.release_pinned(owner)
    assert order == ["wait", "pinned"] and len(cudart.unregistered) == 1


def test_release_pinned_releases_a_split_transformers_streamer():
    released = []
    owner = torch.nn.Linear(2, 2)
    owner._aimm_streamer = types.SimpleNamespace(release=lambda: released.append(True))
    h3_runtime.release_pinned(owner)
    assert released == [True] and "_aimm_streamer" not in owner.__dict__
    h3_runtime.release_pinned(owner)                  # twice is harmless
    assert released == [True]


def test_a_failed_pin_clears_the_cuda_error(monkeypatch):
    """cudaErrorHostMemoryAlreadyRegistered (712) stays the thread's last error; the next kernel check raised it."""
    fake = _Cudart(register_result=712)
    monkeypatch.setattr(torch.cuda, "cudart", lambda: fake)
    cleared = []
    monkeypatch.setattr(h3_runtime, "_clear_cuda_error", lambda: cleared.append(True))
    assert h3_runtime._host_register(torch.empty(16, dtype=torch.uint8)) is False
    assert cleared == [True]
    fake.register_result = 0
    assert h3_runtime._host_register(torch.empty(16, dtype=torch.uint8)) is True
    assert cleared == [True]


def test_flux_denoiser_fit_and_split_with_the_december_19_numbers():
    assert not image.flux_denoiser_fits(DEC19, 19.4)          # Unreal Editor open: 22.3 GB did not fit 19.4
    assert image.flux_denoiser_fits(DEC19, 28.0)
    excess = image.flux_split_excess_gb(DEC19, 19.4)
    assert 5.5 < excess < 6.5                                 # about 9 of 19 double blocks stream
    assert image.flux_split_excess_gb(DEC19, 40.0) == 0.0


class _MM:
    def __init__(self, budget):
        self.budget = budget

    def ram_budget_gb(self):
        return self.budget

    def ram_remaining_gb(self):
        return self.budget


@pytest.mark.parametrize("free_gb,budget", [(2.0, 20.0), (19.4, 4.0)])
def test_flux_split_fails_early_when_streaming_cannot_cover_it(monkeypatch, free_gb, budget):
    import backend.model_manager as mmod

    monkeypatch.setattr(mmod, "free_vram_bytes", lambda: int(free_gb * GIB))
    with pytest.raises(InsufficientMemory):
        image.ImagePipeline()._flux_split_pipeline("/m/flux", object, DEC19, _MM(budget), {})


def test_lora_weights_stay_put_on_a_transformer_that_is_not_split():
    t = torch.nn.Linear(2, 2)
    image.lora_weights_to_card(t)                             # no streamer: nothing moves (CPU-only CI)
    image.lora_weights_to_card(None)
    assert t.weight.device.type == "cpu"


def _inpaint_harness(monkeypatch, family):
    pipe = image.ImagePipeline()
    calls = []

    def load_pipeline(*a, **k):
        raise InsufficientMemory("flux_load", 32.0, 19.4, 20.5)

    monkeypatch.setattr(pipe, "_load_pipeline", load_pipeline)
    monkeypatch.setattr(image, "model_family", lambda path: family)
    monkeypatch.setattr(pipe, "_flux_inpaint_split", lambda path, prompt: calls.append(("split", prompt)))
    monkeypatch.setattr(pipe, "_load_loras", lambda stack: calls.append(("loras", len(stack))))
    monkeypatch.setattr(pipe, "_unload_adapters", lambda *a, **k: None)
    monkeypatch.setattr(pipe, "_generate_inpaint_loaded", lambda *a, **k: "result")
    return pipe, calls


def test_a_flux_face_pass_that_does_not_fit_whole_runs_split(monkeypatch):
    import backend.model_manager as mmod

    monkeypatch.setattr(mmod, "get_model_manager", lambda: types.SimpleNamespace(
        stage=lambda *a, **k: _Null()))
    pipe, calls = _inpaint_harness(monkeypatch, "flux")
    out = pipe.generate_inpaint("/m/flux", "T4R4 face", "/s.png", "/m.png", lora_stack=[{"lora_id": "x"}])
    assert out == "result" and calls == [("split", "T4R4 face"), ("loras", 1)]


def test_other_families_still_fail_insufficient_memory(monkeypatch):
    pipe, calls = _inpaint_harness(monkeypatch, "zimage")
    with pytest.raises(InsufficientMemory):
        pipe.generate_inpaint("/m/z", "p", "/s.png", "/m.png")
    assert calls == []


class _Null:
    def __enter__(self):
        return {}

    def __exit__(self, *exc):
        return False


def test_a_flat_black_still_fails_instead_of_saving():
    from PIL import Image

    with pytest.raises(h3_runtime.RenderNotFinite, match="render_invalid"):
        h3_runtime.check_not_flat(Image.new("RGB", (1344, 768), (0, 0, 0)), "the H3-Image still")
    still = Image.new("RGB", (8, 8), (0, 0, 0))
    still.putpixel((3, 3), (40, 90, 120))
    h3_runtime.check_not_flat(still, "a real still")             # any detail passes
