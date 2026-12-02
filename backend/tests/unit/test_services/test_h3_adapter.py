"""H3 routing plan (v1.5 Section B4) and the CORE-01 operation contract."""
import json

import pytest

from backend.config import get_settings
from backend.pipelines.adapters import (
    CoreOperation, EngineNotReady, RoutingError, ShotRequest, get_adapter, parse_core_operation,
)
from backend.pipelines.adapters.gates import refresh_gates


@pytest.fixture
def gates(tmp_path, monkeypatch):
    """Point the gate reader at a temp results dir; write(status) sets h3_ref2va."""
    monkeypatch.setattr(get_settings(), "PHASE0_RESULTS_DIR", str(tmp_path))
    refresh_gates()

    def write(status: str | None):
        path = tmp_path / "h3_ref2va.json"
        if status is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(json.dumps({"model_key": "h3_ref2va", "status": status}))
        refresh_gates()

    yield write
    refresh_gates()


def _req(**kw) -> ShotRequest:
    return ShotRequest(project_id="p", base_variant="turbo4", **kw)


def test_internal_route_names_are_not_operations():
    for name in ("t2va", "fl2va", "ref2va", "t2v", "i2v", "v2v", "r2v", "rv2v", "upscale"):
        with pytest.raises(RoutingError) as exc:
            parse_core_operation(name)
        assert exc.value.error_code == "unknown_core_operation"
    assert parse_core_operation("keep_consistent") is CoreOperation.keep_consistent


def test_generate_routes_to_fl2va(gates):
    gates("pass")
    h3 = get_adapter("minimax_h3")
    t = h3.plan(CoreOperation.generate_shot, _req())
    assert (t.tool_id, t.native, t.mode, t.partition, t.steps) == ("h3.fl2va.t2va", True, "t2va", "fl2va", 4)
    t = h3.plan(CoreOperation.generate_shot, _req(first_frame_asset_id="a"))
    assert (t.mode, t.native) == ("fl2va", True)


def test_ref2va_routes_native_when_gate_passes(gates):
    gates("pass")
    h3 = get_adapter("minimax_h3")
    for op, req in ((CoreOperation.continue_shot, _req(source_asset_id="s")),
                    (CoreOperation.edit_shot, _req(source_asset_id="s", edit_in_ms=0, edit_out_ms=1000)),
                    (CoreOperation.keep_consistent, _req(reference_asset_ids=["r1", "r2"]))):
        t = h3.plan(op, req)
        assert t.native and t.partition == "ref2va" and t.phase0_gate == "h3_ref2va", op


@pytest.mark.parametrize("status", [None, "gated_no_access", "error", "fail_vram"])
def test_ref2va_falls_back_when_gate_has_not_passed(gates, status):
    gates(status)
    t = get_adapter("minimax_h3").plan(CoreOperation.continue_shot, _req(source_asset_id="s"))
    assert t.native is False and t.partition == "fl2va" and "h3_ref2va" in t.fallback_reason


def test_restore_is_fallback_only(gates):
    gates("pass")
    t = get_adapter("minimax_h3").plan(CoreOperation.restore_refine, _req(source_asset_id="s"))
    assert t.native is False and t.partition is None and "Context-IR" in t.fallback_reason


@pytest.mark.parametrize("op,req", [
    (CoreOperation.continue_shot, {}),
    (CoreOperation.edit_shot, {"source_asset_id": "s"}),
    (CoreOperation.edit_shot, {"source_asset_id": "s", "edit_in_ms": 500, "edit_out_ms": 100}),
    (CoreOperation.keep_consistent, {}),
    (CoreOperation.restore_refine, {}),
])
def test_missing_inputs(gates, op, req):
    gates("pass")
    with pytest.raises(RoutingError) as exc:
        get_adapter("minimax_h3").plan(op, _req(**req))
    assert exc.value.error_code == "source_asset_required"


def test_variant_sets_steps_and_trace(gates):
    gates("pass")
    t = get_adapter("minimax_h3").plan(CoreOperation.generate_shot, ShotRequest(project_id="p", base_variant="quality"))
    assert (t.base_variant, t.steps) == ("quality", 20)


def test_run_is_not_ready_until_phase3():
    with pytest.raises(EngineNotReady) as exc:
        get_adapter("minimax_h3").run(CoreOperation.generate_shot, _req())
    assert exc.value.error_code == "engine_not_ready"


def test_dropped_families_have_no_adapter():
    for family in ("ltx_2_5", "wan_bernini"):
        with pytest.raises(RoutingError):
            get_adapter(family)


def test_celery_declares_only_h3_engine_queues():
    from backend.celery_app import celery_app

    queues = set(celery_app.conf.task_queues)
    assert {"gpu_h3", "gpu_audio", "import_cpu", "high", "medium", "default", "low"} <= queues
    assert not {"gpu_ltx", "gpu_wan"} & queues
