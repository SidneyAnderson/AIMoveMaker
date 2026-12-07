"""v1.6 C16: staged model execution and the system-RAM budget (psutil and torch mocked)."""
import sys
import types

import pytest

from backend import model_manager as mmod
from backend.model_manager import GIB, InsufficientMemory, ModelManager, budget_fraction, plan_stage


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("MM_SYSTEM_RAM_BUDGET_FRACTION", raising=False)
    monkeypatch.delenv("MM_SYSTEM_RAM_BUDGET_ADMIN_RAISED", raising=False)


def _fake_psutil(monkeypatch, available_gb):
    state = {"avail": int(available_gb * GIB)}
    mod = types.SimpleNamespace(virtual_memory=lambda: types.SimpleNamespace(available=state["avail"]))
    monkeypatch.setitem(sys.modules, "psutil", mod)
    return state


def _fake_torch(monkeypatch, free_gb=30.0):
    calls = {"empty_cache": 0}
    cuda = types.SimpleNamespace(
        is_available=lambda: True,
        mem_get_info=lambda: (int(free_gb * GIB), int(32 * GIB)),
        synchronize=lambda: None,
        empty_cache=lambda: calls.__setitem__("empty_cache", calls["empty_cache"] + 1),
        reset_peak_memory_stats=lambda: None,
        max_memory_reserved=lambda: int(24 * GIB),
        max_memory_allocated=lambda: int(22 * GIB),
    )
    monkeypatch.setitem(sys.modules, "torch", types.SimpleNamespace(cuda=cuda))
    return calls


def test_budget_defaults_to_half_and_is_capped(monkeypatch):
    assert budget_fraction() == 0.5
    monkeypatch.setenv("MM_SYSTEM_RAM_BUDGET_FRACTION", "0.25")
    assert budget_fraction() == 0.25
    monkeypatch.setenv("MM_SYSTEM_RAM_BUDGET_FRACTION", "0.8")
    assert budget_fraction() == 0.5  # an Admin must raise it
    monkeypatch.setenv("MM_SYSTEM_RAM_BUDGET_ADMIN_RAISED", "true")
    assert budget_fraction() == 0.8
    monkeypatch.setenv("MM_SYSTEM_RAM_BUDGET_FRACTION", "junk")
    assert budget_fraction() == 0.5


def test_budget_uses_available_ram_from_psutil(monkeypatch):
    _fake_psutil(monkeypatch, 43.0)
    assert mmod.ram_budget_bytes() == int(43 * GIB * 0.5)


def test_plan_stage_vram_first():
    plan = plan_stage("flux_encode", {"text_encoder": 0.23, "text_encoder_2": 9.1}, vram_free_gb=28,
                      ram_budget_gb=21.5)
    assert plan["placement"] == "gpu" and plan["cpu"] == []


def test_plan_stage_offloads_only_the_excess_within_budget():
    plan = plan_stage("all", {"transformer": 22.2, "text_encoder_2": 9.1, "vae": 0.16}, vram_free_gb=28,
                      ram_budget_gb=21.5)
    assert plan["placement"] == "offload"
    assert plan["gpu"] == ["transformer", "vae"] and plan["cpu"] == ["text_encoder_2"]
    assert plan["ram_offload_gb"] == pytest.approx(9.1)


def test_plan_stage_fails_early_instead_of_swapping():
    with pytest.raises(InsufficientMemory) as exc:
        plan_stage("all", {"transformer": 22.2, "text_encoder_2": 9.1}, vram_free_gb=10, ram_budget_gb=8)
    assert exc.value.error_code == "insufficient_memory"
    assert "insufficient_memory" in str(exc.value)


def test_acquire_keeps_one_resident_group(monkeypatch):
    _fake_psutil(monkeypatch, 40)
    calls = _fake_torch(monkeypatch)
    mm = ModelManager()
    released = []
    a = mm.acquire("a", lambda: "A", release=released.append)
    assert mm.acquire("a", lambda: pytest.fail("reloaded")) == a  # reuse, no reload
    mm.acquire("b", lambda: "B", release=released.append)
    assert released == ["A"] and mm.resident_key() == "b"
    mm.release_all()
    assert released == ["A", "B"] and mm.resident_key() is None
    assert calls["empty_cache"] >= 2


def test_stage_records_peaks_and_budget(monkeypatch):
    ram = _fake_psutil(monkeypatch, 40)
    _fake_torch(monkeypatch, free_gb=28)
    mm = ModelManager()
    log = mm.start_job()
    assert log.job_ram_budget == int(40 * GIB * 0.5)
    with mm.stage("flux_text_encode", {"text_encoder_2": 9.1}, check_gpu=False) as row:
        ram["avail"] = int(37 * GIB)  # the stage used 3 GiB of RAM
    rec = log.stages[0]
    assert rec is row and rec["stage"] == "flux_text_encode" and rec["placement"] == "gpu"
    assert rec["ram_peak_used_gb"] == pytest.approx(3.0, abs=0.01)
    assert rec["vram_peak_reserved_gb"] == 24.0 and rec["ram_budget_gb"] == 20.0
    assert "ram_budget_exceeded" not in rec


def test_stage_flags_budget_overrun(monkeypatch):
    ram = _fake_psutil(monkeypatch, 40)
    _fake_torch(monkeypatch)
    mm = ModelManager()
    log = mm.start_job()
    with mm.stage("h3_text_encode", None, check_gpu=False):
        ram["avail"] = int(15 * GIB)  # 25 GiB used > 20 GiB budget
    assert log.stages[0]["ram_budget_exceeded"] is True


def test_stage_preflight_raises_before_loading(monkeypatch):
    _fake_psutil(monkeypatch, 10)  # budget 5 GiB
    _fake_torch(monkeypatch, free_gb=12)
    mm = ModelManager()
    mm.start_job()
    with pytest.raises(InsufficientMemory):
        with mm.stage("flux_all", {"transformer": 22.2, "text_encoder_2": 9.1}, check_gpu=False):
            pytest.fail("stage body must not run")


FLUX_SIZES = {"transformer": 22.17, "vae": 0.16, "text_encoder": 0.23, "text_encoder_2": 9.12}


def test_flux_resident_when_only_t5_spills(monkeypatch):
    from backend.pipelines.image import ImagePipeline

    _fake_psutil(monkeypatch, 43)
    _fake_torch(monkeypatch, free_gb=30.0)
    mm = ModelManager()
    mm.start_job()
    assert ImagePipeline()._flux_mode("/m/flux", FLUX_SIZES, mm) == "resident"


def test_flux_staged_when_transformer_and_t5_do_not_fit(monkeypatch):
    from backend.pipelines.image import ImagePipeline

    _fake_psutil(monkeypatch, 43)  # budget 21.5 GiB: T5 plus the transformer excess would not fit
    _fake_torch(monkeypatch, free_gb=20.0)
    mm = ModelManager()
    mm.start_job()
    pipe = ImagePipeline()
    assert pipe._flux_mode("/m/flux", FLUX_SIZES, mm) == "staged"
    assert "/m/flux" not in pipe.__dict__.get("_flux_modes", {})  # re-planned next time


def test_flux_whole_pipeline_on_a_bigger_card(monkeypatch):
    from backend.pipelines.image import ImagePipeline

    _fake_psutil(monkeypatch, 43)
    _fake_torch(monkeypatch, free_gb=46.0)
    mm = ModelManager()
    mm.start_job()
    assert ImagePipeline()._flux_mode("/m/flux", FLUX_SIZES, mm) == "resident"


def test_component_sizes_count_floats_at_the_load_dtype(tmp_path):
    import json as _json
    import struct

    from backend.pipelines.image import component_sizes_gb

    sub = tmp_path / "transformer"
    sub.mkdir()
    header = _json.dumps({"w": {"dtype": "F32", "shape": [1024, 1024], "data_offsets": [0, 4 * 1024 * 1024]},
                          "q": {"dtype": "U8", "shape": [1024], "data_offsets": [0, 1024]}}).encode()
    (sub / "model.safetensors").write_bytes(struct.pack("<Q", len(header)) + header)
    gib = 1024**3
    assert component_sizes_gb(str(tmp_path))["transformer"] * gib == 2 * 1024 * 1024 + 1024  # F32 counted as bf16
    assert component_sizes_gb(str(tmp_path), None)["transformer"] * gib == 4 * 1024 * 1024 + 1024
