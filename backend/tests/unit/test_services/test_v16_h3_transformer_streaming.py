"""v1.6 C16-07: the H3 transformer streams the blocks that do not fit from RAM, inside the C16 budget."""
import types

import pytest

from backend import model_manager as mmod
from backend.engines import h3_runtime as hr
from backend.model_manager import GIB, InsufficientMemory


def test_denoise_headroom_scales_with_size_and_references():
    full = hr.denoise_headroom_gb("fl2va", 1344, 768, 124)
    assert full == hr.DENOISE_HEADROOM_GB["fl2va"]
    assert hr.denoise_headroom_gb("fl2va", 1024, 576, 124) < full
    two = hr.denoise_headroom_gb("ref2va", 1344, 768, 124, 2)
    six = hr.denoise_headroom_gb("ref2va", 1344, 768, 124, 6)
    assert two == hr.DENOISE_HEADROOM_GB["ref2va"] + 2 * hr.DENOISE_HEADROOM_PER_REF_GB
    assert six > two > full


class _Pipe:
    def __init__(self):
        self.components = {}

    def update_components(self, **kw):
        self.components.update(kw)


def _runtime(monkeypatch, *, tr_gb, free_gb, budget_gb):
    placed = {}
    monkeypatch.setattr(hr.os.path, "getsize", lambda p: int(tr_gb * GIB))
    monkeypatch.setattr(mmod, "free_vram_bytes", lambda: int(free_gb * GIB))
    monkeypatch.setattr(mmod.get_model_manager(), "ram_budget_gb", lambda: budget_gb)
    monkeypatch.setattr(hr, "load_modelopt_component", lambda *a, **k: "model")

    def place(model, excess, prefetch=False):
        placed["prefetch"] = prefetch
        placed["excess"] = excess
        return 0 if excess <= 0 else 7
    monkeypatch.setattr(hr, "_place_split", place)
    rt = hr.H3Runtime(hr.H3Checkpoints("m", "te.pth", "tr.pth", "ref2va"))
    rt.pipe = _Pipe()
    rt.lora_specs = []
    return rt, placed


def test_transformer_fits_on_the_card(monkeypatch):
    rt, placed = _runtime(monkeypatch, tr_gb=16.0, free_gb=30.8, budget_gb=21.5)
    rt._reload_transformer(headroom_gb=9.0)
    assert placed["excess"] == 0 and rt.tr_placement == "gpu" and rt.transformer_resident


def test_placement_is_capped_at_the_pass_line(monkeypatch):
    from backend.core_video import VRAM_PASS_LINE_GB
    _runtime(monkeypatch, tr_gb=18.0, free_gb=30.8, budget_gb=21.5)
    line = VRAM_PASS_LINE_GB * 1e9 / GIB - hr.LINE_MARGIN_GIB
    assert hr.usable_vram_gb() == pytest.approx(line)  # the card has more free, the line is lower
    monkeypatch.setattr(mmod, "free_vram_bytes", lambda: int(12.0 * GIB))
    assert hr.usable_vram_gb() == pytest.approx(12.0)


def test_transformer_streams_only_the_excess(monkeypatch):
    rt, placed = _runtime(monkeypatch, tr_gb=18.0, free_gb=30.8, budget_gb=21.5)
    rt._reload_transformer(headroom_gb=16.0)
    assert placed["excess"] == pytest.approx(18.0 - (hr.usable_vram_gb() - 16.0))
    assert rt.tr_placement.startswith("split (7 blocks streamed") and placed["prefetch"] is hr.TRANSFORMER_PREFETCH


def test_retry_streams_more_and_caps_at_the_whole_model(monkeypatch):
    rt, placed = _runtime(monkeypatch, tr_gb=18.0, free_gb=30.8, budget_gb=21.5)
    rt._reload_transformer(headroom_gb=16.0, extra_stream_gb=6.0)
    assert placed["excess"] == pytest.approx(18.0 - (hr.usable_vram_gb() - 16.0) + 6.0)
    rt._reload_transformer(headroom_gb=16.0, extra_stream_gb=60.0)
    assert placed["excess"] == pytest.approx(18.0)


def test_streaming_past_the_ram_budget_fails_early(monkeypatch):
    rt, placed = _runtime(monkeypatch, tr_gb=18.0, free_gb=10.0, budget_gb=4.0)
    with pytest.raises(InsufficientMemory) as err:
        rt._reload_transformer(headroom_gb=8.0)
    assert err.value.error_code == "insufficient_memory" and "excess" not in placed


def test_loras_attach_before_placement(monkeypatch):
    rt, placed = _runtime(monkeypatch, tr_gb=18.0, free_gb=30.8, budget_gb=21.5)
    order = []
    rt.lora_specs = [("a.safetensors", 1.0)]
    monkeypatch.setattr(rt, "set_loras", lambda specs: order.append("loras") or {"lora0_a": 12})
    inner = hr._place_split
    monkeypatch.setattr(hr, "_place_split", lambda m, e, prefetch=False: order.append("place") or inner(m, e))
    rt._reload_transformer(headroom_gb=16.0)
    assert order == ["loras", "place"] and rt.lora_layers == {"lora0_a": 12}
