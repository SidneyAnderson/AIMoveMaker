"""bf16 components load from the vendor's safetensors shards by mmap (quality first, December 13, 2026)."""
import pytest

torch = pytest.importorskip("torch")
safetensors_torch = pytest.importorskip("safetensors.torch")

from backend.engines.h3_runtime import _match_prefixes, component_bf16_gb, mmap_safetensors  # noqa: E402


def test_mmap_safetensors_matches_the_saved_tensors(tmp_path):
    tensors = {"a.weight": torch.randn(7, 5).to(torch.bfloat16), "b.bias": torch.arange(3, dtype=torch.float32),
               "c.scale": torch.ones(2, 2, dtype=torch.float16)}
    path = tmp_path / "model-00001-of-00001.safetensors"
    safetensors_torch.save_file(tensors, str(path))
    loaded = mmap_safetensors(str(path))
    assert set(loaded) == set(tensors)
    for name, value in tensors.items():
        assert loaded[name].dtype == value.dtype and torch.equal(loaded[name], value)
    assert component_bf16_gb(str(tmp_path.parent), tmp_path.name) == pytest.approx(path.stat().st_size / 1024**3)


def test_prefixes_are_matched_to_the_module_tree():
    state = {"model.layers.0.w": 1, "lm_head.weight": 2}
    assert _match_prefixes(state, {"layers.0.w", "lm_head.weight"}) == {"layers.0.w": 1, "lm_head.weight": 2}


def _block_file(tmp_path):
    """Two 'layers' in one shard, saved in a mixed order, plus a tensor of another layer between them."""
    tensors = {"l0.a": torch.randn(64, 33).to(torch.bfloat16), "l1.a": torch.randn(17).to(torch.float32),
               "l0.b": torch.arange(11, dtype=torch.float16), "l1.b": torch.randn(5, 5).to(torch.bfloat16)}
    path = tmp_path / "s.safetensors"
    safetensors_torch.save_file(tensors, str(path))
    return tensors, mmap_safetensors(str(path))


def test_streamed_layers_are_read_from_their_shard_with_large_reads(tmp_path):
    """December 14, 2026: cold, mmap page faults streamed at about 0.18 GB/s against 4.2 GB/s for plain reads. The
    file streamer reads each layer's byte span into a staging buffer; every tensor must come back bit-exact."""
    import numpy as np

    from backend.engines.h3_runtime import plan_file_reads, read_spans

    tensors, loaded = _block_file(tmp_path)
    for layer in ("l0", "l1"):
        names = [n for n in tensors if n.startswith(layer)]
        plan = plan_file_reads([loaded[n] for n in names])
        assert plan is not None
        reads, views, nbytes = plan
        assert len(reads) == 1  # one span per file: the gap between a layer's tensors is read, not skipped
        assert reads[0][2] % 512 == reads[0][1] % 512  # same alignment in the buffer as in the file
        buf = torch.empty(nbytes, dtype=torch.uint8)
        fds: dict = {}
        read_spans(reads, buf.numpy(), fds)
        for t, off, n in views:
            got = buf[off:off + n].view(t.dtype).view(t.shape)
            assert torch.equal(got, t)
        for fd in fds.values():
            import os

            os.close(fd)


def test_tensors_not_from_a_shard_fall_back_to_the_old_path(tmp_path):
    from backend.engines.h3_runtime import plan_file_reads

    _, loaded = _block_file(tmp_path)
    assert plan_file_reads([loaded["l0.a"], torch.zeros(3)]) is None


def test_a_stale_index_entry_is_not_trusted():
    """An index entry whose address now belongs to another tensor (its model was released) is dropped."""
    from backend.engines.h3_runtime import plan_file_reads

    t = torch.zeros(8, dtype=torch.bfloat16)
    index = {t.data_ptr(): ("/nonexistent", 0, 16, 1, 99)}
    assert plan_file_reads([t], index) is None
    assert t.data_ptr() not in index


def test_readahead_asks_for_the_shard_ranges(tmp_path):
    from backend.engines.h3_runtime import readahead

    tensors, loaded = _block_file(tmp_path)
    expected = sum(v.numel() * v.element_size() for v in tensors.values())
    assert readahead(loaded.values()) >= expected
    assert readahead([torch.zeros(3)]) == 0


def test_parallel_chunked_reads_give_the_same_bytes(tmp_path, monkeypatch):
    """Eight 64 MB reads in flight (December 15, 2026: 3.97 GB/s cold against 0.93 GB/s for one stream). Small chunks
    here so every span is cut into several pieces."""
    import os
    from concurrent.futures import ThreadPoolExecutor

    from backend.engines import h3_runtime

    monkeypatch.setattr(h3_runtime, "READ_CHUNK", 100)
    tensors, loaded = _block_file(tmp_path)
    plan = h3_runtime.plan_file_reads([loaded[n] for n in tensors])
    reads, views, nbytes = plan
    buf = torch.empty(nbytes, dtype=torch.uint8)
    fds: dict = {}
    with ThreadPoolExecutor(4) as pool:
        h3_runtime.read_spans(reads, buf.numpy(), fds, pool)
    for t, off, n in views:
        assert torch.equal(buf[off:off + n].view(t.dtype).view(t.shape), t)
    for fd in fds.values():
        os.close(fd)
    assert h3_runtime.readahead(loaded.values()) >= sum(v.numel() * v.element_size() for v in tensors.values())


def test_the_read_note_reports_size_time_and_rate():
    from types import SimpleNamespace

    from backend.engines.h3_runtime import stream_read_note

    files = SimpleNamespace(read_bytes=22 * 1024**3, read_s=2.0)
    assert stream_read_note(SimpleNamespace(files=files)) == "22.0 GB read in 2.0 s, 11.00 GB/s"
    assert stream_read_note(SimpleNamespace(files=None)) is None
    assert stream_read_note(None) is None
