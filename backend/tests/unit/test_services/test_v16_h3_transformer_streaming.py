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


def _runtime(monkeypatch, *, tr_gb, free_gb, budget_gb, remaining_gb=None):
    remaining_gb = budget_gb if remaining_gb is None else remaining_gb
    placed = {}
    monkeypatch.setattr(hr.os.path, "getsize", lambda p: int(tr_gb * GIB))
    monkeypatch.setattr(mmod, "free_vram_bytes", lambda: int(free_gb * GIB))
    monkeypatch.setattr(mmod.get_model_manager(), "ram_budget_gb", lambda: budget_gb)
    monkeypatch.setattr(mmod.get_model_manager(), "ram_remaining_gb", lambda: remaining_gb)
    monkeypatch.setattr(hr, "load_modelopt_component", lambda *a, **k: "model")

    def place(model, excess, pinned=False):
        placed["pinned"] = pinned
        placed["excess"] = excess
        if excess <= 0:
            return 0, None
        pin = excess if pinned is True else float(pinned or 0)
        return 7, (types.SimpleNamespace(pinned=True, nbytes=int(pin * GIB), release=lambda: None) if pin else None)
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
    assert placed["pinned"] == pytest.approx(placed["excess"])  # 21.5 GB remaining covers it and the reserve
    assert "from pinned RAM" in rt.tr_placement and "mmap" not in rt.tr_placement


def test_streamed_blocks_fall_back_to_mmap_without_room_in_the_budget(monkeypatch):
    rt, placed = _runtime(monkeypatch, tr_gb=18.0, free_gb=30.8, budget_gb=21.5, remaining_gb=3.0)
    rt._reload_transformer(headroom_gb=16.0)
    assert placed["excess"] > 3.0 and placed["pinned"] == 0
    assert "from mmap" in rt.tr_placement and "pinned" not in rt.tr_placement


def test_pinned_part_is_sized_to_leave_the_denoise_reserve(monkeypatch):
    rt, placed = _runtime(monkeypatch, tr_gb=18.0, free_gb=30.8, budget_gb=24.7, remaining_gb=10.0)
    rt._reload_transformer(headroom_gb=16.5)
    want = (10.0 - hr.DENOISE_RAM_RESERVE_GB) / hr.PINNED_RAM_FACTOR
    assert placed["pinned"] == pytest.approx(want) and placed["pinned"] < placed["excess"]
    assert "pinned RAM" in rt.tr_placement and "from mmap" in rt.tr_placement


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
    monkeypatch.setattr(hr, "_place_split", lambda m, e, pinned=False: order.append("place") or inner(m, e, pinned))
    rt._reload_transformer(headroom_gb=16.0)
    assert order == ["loras", "place"] and rt.lora_layers == {"lora0_a": 12}


def test_block_streamer_moves_weights_into_one_buffer():
    torch = pytest.importorskip("torch")
    layers = [torch.nn.Sequential(torch.nn.Linear(8, 4), torch.nn.LayerNorm(4)) for _ in range(2)]
    before = [p.detach().clone() for layer in layers for p in layer.parameters()]
    streamer = hr.BlockStreamer(layers)
    after = list(p for layer in layers for p in layer.parameters())
    assert all(torch.equal(a, b) for a, b in zip(before, after))
    base = streamer.buf.data_ptr()
    assert all(base <= p.data_ptr() < base + streamer.buf.numel() for p in after)
    assert streamer.nbytes >= sum(p.numel() * p.element_size() for p in after)
    assert len(streamer.hooks) == 4
    streamer.release()
    assert streamer.hooks == [] and streamer.buf is None


def test_text_encode_headroom_per_reference():
    assert hr.text_encode_headroom_gb("fl2va", 0) == 4.0
    lean = [hr.text_encode_headroom_gb("ref2va", n) for n in (1, 2, 4, 6)]
    measured = [3.22, 4.60, 8.26, 12.38]  # GiB allocated, MesaAI 2026-12-07
    assert all(h > m for h, m in zip(lean, measured)) and lean[-1] < 20
    assert hr.text_encode_headroom_gb("ref2va", 2, lean=False) == 18.0


def test_lean_encode_captures_the_conditioning_layer_and_stops():
    torch = pytest.importorskip("torch")
    ran = []

    class Layer(torch.nn.Module):
        def __init__(self, i):
            super().__init__()
            self.i = i

        def forward(self, h):
            ran.append(self.i)
            return (h + 1,)

    class LM(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.layers = torch.nn.ModuleList(Layer(i) for i in range(6))

    class Model(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.language_model = LM()

        def forward(self, input_ids, **kw):
            h = torch.zeros(1, input_ids.shape[1], 2)
            for layer in self.language_model.layers:
                h = layer(h)[0]
            return h

    te = types.SimpleNamespace(config=types.SimpleNamespace(text_config=types.SimpleNamespace(num_hidden_layers=6)),
                               model=Model(), dtype=torch.float32)
    proc = types.SimpleNamespace(create_mm_token_type_ids=lambda ids: [[0] * len(ids[0])])
    out = hr.lean_qwen3vl_prompt_embeds(te, proc, [1, 2, 3], text_encoder_layer=4, device="cpu", dtype=torch.float32)
    assert ran == [0, 1, 2, 3]            # stopped after decoder layer 3 = hidden_states[4]
    assert torch.equal(out, torch.full((1, 3, 2), 4.0))


def test_lora_weights_count_in_the_placement(monkeypatch):
    rt, placed = _runtime(monkeypatch, tr_gb=18.0, free_gb=30.8, budget_gb=21.5)
    rt._reload_transformer(headroom_gb=9.2)
    without = placed["excess"]
    rt, placed = _runtime(monkeypatch, tr_gb=18.0, free_gb=30.8, budget_gb=21.5)
    rt.lora_specs = [{"path": "a"}]
    monkeypatch.setattr(rt, "set_loras", lambda specs: {"stage12": 416})
    monkeypatch.setattr(hr, "_module_gb", lambda m: 18.9)
    rt._reload_transformer(headroom_gb=9.2)
    assert placed["excess"] == pytest.approx(without + 0.9)
