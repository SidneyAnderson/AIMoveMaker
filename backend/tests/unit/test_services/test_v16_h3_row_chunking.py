"""v1.6 C16-09: row-chunked H3 blocks give the stock results with a smaller activation peak."""
import types

import pytest
import torch
from torch import nn

from backend.engines import h3_runtime as rt


def _rotary(x, cos, sin):  # same maths as diffusers' MiniMax-H3 _apply_rotary_emb
    d = cos.shape[-1]
    xr, xp = x[..., :d], x[..., d:]
    cos, sin = cos.to(x.dtype)[None, :, None, :], sin.to(x.dtype)[None, :, None, :]
    x1, x2 = xr.chunk(2, dim=-1)
    return torch.cat((xr * cos + torch.cat((-x2, x1), dim=-1) * sin, xp), dim=-1).contiguous()


def _sdpa(q, k, v, attn_mask=None, dropout_p=0.0, is_causal=False, backend=None, parallel_config=None):
    out = torch.nn.functional.scaled_dot_product_attention(q.transpose(1, 2), k.transpose(1, 2), v.transpose(1, 2))
    return out.transpose(1, 2)


class _Attn(nn.Module):
    def __init__(self, hidden=32, heads=4, head_dim=8):
        super().__init__()
        self.head_dim, self.fused_projections = head_dim, False
        self.to_q, self.to_k, self.to_v = (nn.Linear(hidden, heads * head_dim, bias=False) for _ in range(3))
        self.norm_q, self.norm_k = nn.RMSNorm(head_dim), nn.RMSNorm(head_dim)
        self.to_out = nn.ModuleList([nn.Linear(heads * head_dim, hidden, bias=False), nn.Dropout(0.0)])


def _stock(attn, h, rotary_emb=None, attention_mask=None):
    q, k, v = (f(h).unflatten(-1, (-1, attn.head_dim)) for f in (attn.to_q, attn.to_k, attn.to_v))
    q, k = attn.norm_q(q), attn.norm_k(k)
    q, k = _rotary(q, *rotary_emb), _rotary(k, *rotary_emb)
    out = _sdpa(q, k, v).flatten(2, 3).type_as(q)
    return attn.to_out[1](attn.to_out[0](out))


def test_chunked_attention_matches_stock():
    torch.manual_seed(0)
    attn, h = _Attn(), torch.randn(1, 37, 32)
    ang = torch.randn(37, 6)
    rot = (ang.cos(), ang.sin())
    proc = rt.ChunkedH3AttnProcessor(_stock, rows=8, attention_fn=_sdpa, rotary_fn=_rotary)
    with torch.no_grad():
        assert torch.allclose(proc(attn, h, rot), _stock(attn, h, rot), atol=1e-5)
        short = torch.randn(1, 5, 32)
        assert torch.equal(proc(attn, short, (ang[:5].cos(), ang[:5].sin())),
                           _stock(attn, short, (ang[:5].cos(), ang[:5].sin())))


def test_chunked_ff_matches_stock_and_skips_mmap_streamed_blocks():
    torch.manual_seed(0)

    def block():
        b = nn.Module()
        b.ff = nn.Sequential(nn.Linear(32, 64), nn.SiLU(), nn.Linear(64, 32))
        b.attn = types.SimpleNamespace(processor=_stock)
        return b

    model = nn.Module()
    model.transformer_blocks = nn.ModuleList([block(), block(), block()])
    model.transformer_blocks[2]._mm_mmap_streamed = True
    h = torch.randn(2, 50, 32)
    with torch.no_grad():
        ref = model.transformer_blocks[0].ff(h)
        assert rt.install_row_chunking(model, rows=16) == 2
        assert torch.allclose(model.transformer_blocks[0].ff(h), ref, atol=1e-6)
    assert isinstance(model.transformer_blocks[0].attn.processor, rt.ChunkedH3AttnProcessor)
    assert model.transformer_blocks[2].attn.processor is _stock
    assert rt.install_row_chunking(model, rows=16) == 2  # idempotent: no double wrapping
    assert model.transformer_blocks[0].attn.processor.stock is _stock


def test_row_chunking_can_be_disabled():
    model = nn.Module()
    model.transformer_blocks = nn.ModuleList()
    assert rt.install_row_chunking(model, rows=0) == 0


def test_module_gb_counts_buffers():
    m = nn.Linear(256, 256, bias=False)
    m.register_buffer("scale", torch.zeros(256, 256))
    assert rt._module_gb(m) == pytest.approx(2 * 256 * 256 * 4 / 1024**3)


def test_headroom_uses_the_stock_figures_when_chunking_is_off(monkeypatch):
    chunked = rt.denoise_headroom_gb("ref2va", 1344, 768, 124, 6)
    monkeypatch.setattr(rt, "ROW_CHUNK", 0)
    stock = rt.denoise_headroom_gb("ref2va", 1344, 768, 124, 6)
    assert stock == rt.STOCK_DENOISE_HEADROOM_GB["ref2va"] + 6 * rt.STOCK_DENOISE_HEADROOM_PER_REF_GB
    assert chunked < stock
