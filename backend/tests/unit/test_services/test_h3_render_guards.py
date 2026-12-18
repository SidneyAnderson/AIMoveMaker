"""December 17, 2026: a quality-base render came out black and was saved as done, and the next one paged to system
memory because the VRAM planner could not see what Windows programs held. These guard both."""
import sys
import types

import pytest

torch = pytest.importorskip("torch")

from backend import model_manager as mmod  # noqa: E402
from backend.engines import h3_runtime as hr  # noqa: E402
from backend.model_manager import GIB  # noqa: E402


def _fake_cuda(monkeypatch, free_gb):
    cuda = types.SimpleNamespace(is_available=lambda: True, mem_get_info=lambda: (int(free_gb * GIB), int(32 * GIB)))
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=cuda))


def test_free_vram_takes_the_whole_card_view_when_it_is_smaller(monkeypatch):
    # torch under WSL said 28.9 GB free while Windows programs held about 8 GB of the card
    _fake_cuda(monkeypatch, 28.9)
    monkeypatch.setattr(mmod, "card_free_bytes", lambda: int(21.0 * GIB))
    assert mmod.free_vram_bytes() == int(21.0 * GIB)


def test_free_vram_keeps_torch_view_when_the_card_cannot_be_read(monkeypatch):
    _fake_cuda(monkeypatch, 28.9)
    monkeypatch.setattr(mmod, "card_free_bytes", lambda: None)
    assert mmod.free_vram_bytes() == int(28.9 * GIB)
    monkeypatch.setattr(mmod, "card_free_bytes", lambda: int(30.0 * GIB))
    assert mmod.free_vram_bytes() == int(28.9 * GIB)


def test_check_finite_passes_clean_tensors_and_names_the_bad_one():
    hr.check_finite((torch.zeros(4), torch.ones(3)), "x")
    hr.check_finite(types.SimpleNamespace(sample=torch.ones(2)), "decode")
    hr.check_finite(torch.arange(3), "integers are not checked")
    with pytest.raises(hr.RenderNotFinite, match="video VAE decode holds 1 NaN or inf values of 3"):
        hr.check_finite(types.SimpleNamespace(sample=torch.tensor([0.0, float("nan"), 1.0])), "the video VAE decode")
    with pytest.raises(hr.RenderNotFinite, match=r"\(output 1\)"):
        hr.check_finite((torch.ones(2), torch.tensor([float("inf")])), "pred")


class _Transformer(torch.nn.Module):
    def __init__(self, bad_from_call: int):
        super().__init__()
        self.calls, self.bad_from = 0, bad_from_call

    def forward(self, x):
        self.calls += 1
        audio = torch.zeros(2)
        if self.calls >= self.bad_from:
            audio = torch.tensor([0.0, float("nan")])
        return x, audio


def test_denoise_guard_stops_at_the_first_bad_step_and_can_be_removed():
    tr = _Transformer(bad_from_call=3)
    handle = hr.guard_denoise_steps(tr)
    tr(torch.ones(2))
    tr(torch.ones(2))
    with pytest.raises(hr.RenderNotFinite, match="prediction at denoise step 3 \\(output 1\\)"):
        tr(torch.ones(2))
    handle.remove()
    tr(torch.ones(2))  # no guard any more


def test_vae_decode_wrapper_rejects_a_nan_decode():
    vae = types.SimpleNamespace(parameters=lambda: [], decode=lambda z: types.SimpleNamespace(sample=z),
                                encode=lambda x: x)
    hr.install_resident_vae_calls(vae, free_gb=lambda: 0.0, remove_offload=lambda m: None,
                                  apply_offload=lambda m: None, to_card=lambda m: (lambda: None))
    assert vae.decode(torch.ones(2)).sample.sum() == 2
    assert torch.isnan(vae.encode(torch.tensor([float("nan")]))).all()  # encode inputs are not judged
    with pytest.raises(hr.RenderNotFinite, match="video VAE decode"):
        vae.decode(torch.tensor([float("nan")]))


def test_a_nan_render_fails_the_job_as_render_invalid():
    exc = hr.RenderNotFinite("render_invalid: x")
    assert isinstance(exc, RuntimeError) and exc.error_code == "render_invalid"
    assert "out of memory" not in str(exc)  # never mistaken for an OOM retry
