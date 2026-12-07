"""v1.6 still routing, LoRA isolation, face pass, resolution whitelist, GPU preflight."""
from PIL import Image

from backend.character_fixtures import EXAMPLE_CHARACTERS
from backend.klein_edit import (
    face_similarity, plan_klein_item_edit, protect_faces_mask, review_item_edit,
)
from backend.face_detail import face_pass_auto_accept, is_excluded_identity_lora, plan_face_detail
from backend.gpu_preflight import GpuBusyExternal, check_gpu_preflight, parse_compute_apps
from backend.pipelines.adapters.base import CoreOperation, ShotRequest
from backend.pipelines.adapters.h3 import MiniMaxH3Adapter
from backend.pipelines.image import ImagePipeline, LoraLoadFailed
from backend.resolutions import (
    apply_center_downscale, h3_legal_resolutions, map_still_to_canvas, model_offered_for_canvas,
    resolve_requested_size,
)
from backend.still_routing import StackLimit, plan_flux_character_still


class _Pipe:
    def __init__(self, fail_path: str | None = None):
        self.adapters: dict[str, str] = {}
        self.active: list[tuple[str, float]] = []
        self.fail_path = fail_path

    def load_lora_weights(self, path, adapter_name):
        if self.fail_path and path == self.fail_path:
            raise RuntimeError("could not read the LoRA")
        self.adapters[adapter_name] = path

    def set_adapters(self, names, adapter_weights):
        self.active = list(zip(names, adapter_weights))

    def delete_adapters(self, names):
        for name in names:
            self.adapters.pop(name, None)
        self.active = [item for item in self.active if item[0] not in names]


def _bind(pipe, stack):
    pipeline = ImagePipeline()
    pipeline._pipe = pipe
    return pipeline


def test_example_characters_are_fixtures_not_a_shipped_seed():
    by_name = {row["name"]: row for row in EXAMPLE_CHARACTERS}
    assert by_name["Deb"]["loras"][0]["seed"] == 1101
    assert by_name["Lance"]["loras"][0]["seed"] == 1102
    assert by_name["Kristen"]["loras"][0]["seed"] == 1103
    assert by_name["Nick"]["loras"][1]["seed"] == 1104 and by_name["Nick"]["loras"][1]["is_keeper"]
    assert by_name["Sierra"]["loras"][0]["seed"] == 1105
    assert by_name["Tara"]["loras"][1]["trigger"] == "TARA" and by_name["Tara"]["loras"][1]["seed"] == 1106
    # Owner, 2026-12-07: TARA (trigger T4R4) is Tara's keeper; TARA_BL stays registered but is not the keeper.
    tara = {lora["file"]: lora for lora in by_name["Tara"]["loras"]}
    assert tara["TARA"]["trigger"] == "T4R4" and tara["TARA"]["is_keeper"]
    assert not tara["TARA_BL"]["is_keeper"]
    assert sum(1 for lora in by_name["Tara"]["loras"] if lora["is_keeper"]) == 1
    assert by_name["Sid"]["loras"][0]["seed"] == 202
    assert by_name["Jen"]["loras"] == [] and by_name["Len"]["loras"] == []


def test_lora_adapters_do_not_bleed_into_the_next_job():
    warm = _Pipe()
    pipeline = _bind(warm, None)
    job_a = [{"name": "SID", "storage_path": "/loras/SID.safetensors", "weight": 1.0, "job_id": "job-a"}]
    job_b = [{"name": "DEB", "storage_path": "/loras/DEB.safetensors", "weight": 1.0, "job_id": "job-b"}]
    with pipeline._bound_loras(job_a):
        during_a = list(warm.active)
    assert during_a and during_a[0][1] == 1.0
    assert pipeline.loaded_adapter_names() == [] and warm.adapters == {} and warm.active == []

    cold = _Pipe()
    with _bind(cold, None)._bound_loras(job_b):
        cold_set = [(path, weight) for _name, weight in cold.active for path in [cold.adapters.get(_name)]]
    with pipeline._bound_loras(job_b):
        warm_set = [(warm.adapters[name], weight) for name, weight in warm.active]
    assert warm_set == cold_set == [("/loras/DEB.safetensors", 1.0)]
    assert pipeline.loaded_adapter_names() == [] and warm.active == []


def test_lora_load_failure_unloads_and_raises():
    pipe = _Pipe(fail_path="/loras/missing.safetensors")
    pipeline = _bind(pipe, None)
    stack = [
        {"name": "SID", "storage_path": "/loras/SID.safetensors", "weight": 1.0, "job_id": "job-a"},
        {"name": "DEB", "storage_path": "/loras/missing.safetensors", "weight": 1.0, "job_id": "job-a"},
    ]
    try:
        pipeline._load_loras(stack)
    except LoraLoadFailed as exc:
        assert exc.error_code == "lora_load_failed" and exc.lora_name == "DEB"
    else:
        raise AssertionError("a failed character LoRA must fail the job")
    assert pipeline.loaded_adapter_names() == [] and pipe.adapters == {} and pipe.active == []


def test_h3_trained_size_is_offered_and_verified():
    rows = h3_legal_resolutions()
    trained = next(r for r in rows if (r["width"], r["height"]) == (1344, 768))
    assert trained["is_default"] is True and trained["is_verified"] is True
    assert not any(r["is_verified"] for r in rows if (r["width"], r["height"]) != (1344, 768))
    assert not any((r["width"], r["height"]) in ((1024, 576), (768, 448)) for r in rows)


def test_flux_matches_h3_except_21_9_and_zimage_maps_down():
    assert model_offered_for_canvas("flux1_dev", 1344, 768)
    assert model_offered_for_canvas("flux1_dev", 768, 1344)
    assert not model_offered_for_canvas("flux1_dev", 1536, 672)
    bad = resolve_requested_size("flux1_dev", 1360, 768, 1344, 768)
    assert bad["error"] == "resolution_not_supported" and "1344x768" in bad["allowed"]
    mapped = map_still_to_canvas("z_image_turbo", 1344, 768)
    assert (mapped["generate_width"], mapped["generate_height"]) == (1536, 864)
    assert mapped["resize"]["upscale"] is False
    klein = map_still_to_canvas("flux_3_image_klein", 1344, 768)
    assert (klein["generate_width"], klein["generate_height"]) == (1360, 768)


def test_center_downscale_refuses_upscale():
    image = Image.new("RGB", (1536, 864), (10, 20, 30))
    out = apply_center_downscale(image, 1344, 768)
    assert out.size == (1344, 768)
    try:
        apply_center_downscale(Image.new("RGB", (640, 360)), 1344, 768)
    except ValueError as exc:
        assert "upscale" in str(exc).lower()
    else:
        raise AssertionError("a smaller still must not be upscaled onto the canvas")


def _character(name, seed, trigger=None):
    return {"name": name, "description": name, "portrait_asset_id": f"portrait-{name}",
            "loras": [{"name": trigger or name.upper(), "trigger": trigger or name.upper(), "strength": 1.0,
                       "seed": seed, "is_keeper": True, "base_model": "FLUX.1 Dev",
                       "storage_path": f"/loras/{name}.safetensors"}]}


def test_flux_character_still_defaults():
    plan = plan_flux_character_still([_character("Deb", 1101, "DEB")], canvas_w=1344, canvas_h=768,
                                     prompt="standing in a kitchen")
    trace = plan["route_trace"]
    assert trace["pipeline"] == "FluxPipeline"
    assert (trace["width"], trace["height"], trace["steps"], trace["guidance"], trace["cfg"]) == (1344, 768, 28, 3.5, 1.0)
    assert trace["lora_strength"] == 1.0 and trace["lora_clip_strength"] == 1.0
    assert trace["scheduler"] == "euler/simple" and trace["negative_prompt"] is None
    assert trace["seeds"] == [1101, 1102, 1103, 1104] and trace["candidates"] == 4
    assert trace["trigger"] == "DEB" and plan["prompt"].startswith("DEB,")
    assert trace["resize"] is None


def test_two_loras_warn_and_three_are_refused():
    two = plan_flux_character_still(
        [_character("Deb", 1101, "DEB"), _character("Sid", 202, "SID")],
        canvas_w=1344, canvas_h=768, allow_stack=True)
    assert two["warnings"] == ["lora_stack_unverified"] and len(two["lora_stack"]) == 2
    try:
        plan_flux_character_still(
            [_character("Deb", 1101), _character("Sid", 202), _character("Nick", 1104)],
            canvas_w=1344, canvas_h=768, allow_stack=True)
    except StackLimit as exc:
        assert exc.error_code == "lora_stack_unverified"
    else:
        raise AssertionError("three character LoRAs are not a measured stack")


def _multi_request(n=3, **options):
    chars = [_character(name, 1100 + i) for i, name in enumerate(["Deb", "Sid", "Nick", "Anna", "Lance", "Kristen"][:n])]
    return ShotRequest(project_id="p", first_frame_asset_id="still",
                       options={"characters": chars, "approved_still_asset_id": "still", **options},
                       reference_asset_ids=["ref"])


def test_multi_character_routes_to_ref2va_by_default():
    """Owner decision December 7, 2026 ("Yes, turn it on"): C7-03 / C13-03."""
    from backend.config import get_settings

    assert get_settings().REF2VA_MULTI_CHARACTER_AVAILABLE is True
    opened = MiniMaxH3Adapter().plan(CoreOperation.generate_shot, _multi_request())
    assert opened.partition == "ref2va" and opened.tool_id == "h3.ref2va.multi_character"
    assert opened.extra["pictures"] == ["still", "portrait-Deb", "portrait-Sid", "portrait-Nick"]
    assert [s["index"] for s in opened.extra["subjects"]] == [1, 2, 3]
    assert opened.extra["suggested_route_on_failure"] == "fl2va" and not opened.extra["profile_unverified"]


def test_multi_character_can_still_be_rendered_on_fl2va():
    held = MiniMaxH3Adapter().plan(CoreOperation.generate_shot, _multi_request(multi_character_route="fl2va"))
    assert held.partition == "fl2va" and held.tool_id == "h3.fl2va"
    assert held.extra["references_dropped"] is True and held.extra["route_chosen"] == "fl2va"
    assert [s["name"] for s in held.extra["subjects"]] == ["Deb", "Sid", "Nick"]


def test_multi_character_returns_to_fl2va_when_the_gate_is_turned_off(monkeypatch):
    from backend.config import get_settings

    monkeypatch.setattr(get_settings(), "REF2VA_MULTI_CHARACTER_AVAILABLE", False)
    held = MiniMaxH3Adapter().plan(CoreOperation.generate_shot, _multi_request())
    assert held.partition == "fl2va" and held.extra["route_chosen"] == "gate_off"
    override = MiniMaxH3Adapter().plan(CoreOperation.generate_shot, _multi_request(ref2va_multi_override=True))
    assert override.partition == "ref2va" and override.extra["profile_unverified"] is True


def test_multi_character_refuses_more_pictures_than_were_measured_when_ref2va_is_forced(monkeypatch):
    from backend.config import get_settings
    from backend.pipelines.adapters.base import RoutingError

    assert MiniMaxH3Adapter().plan(CoreOperation.generate_shot, _multi_request(5)).partition == "ref2va"  # 6 pictures
    # The editor's default route value "ref2va" still takes the large-group path
    assert MiniMaxH3Adapter().plan(CoreOperation.generate_shot, _multi_request(
        6, multi_character_route="ref2va")).extra["route_chosen"] == "large_group_fl2va"
    monkeypatch.setattr(get_settings(), "REF2VA_MULTI_CHARACTER_AVAILABLE", False)
    try:
        MiniMaxH3Adapter().plan(CoreOperation.generate_shot, _multi_request(6, ref2va_multi_override=True))
    except RoutingError as exc:
        assert exc.error_code == "reference_limit" and exc.detail["suggested_route"] == "fl2va"
    else:
        raise AssertionError("seven pictures were never measured")


def test_large_group_routes_explicitly_to_fl2va_from_the_group_still():
    """Trailer feature 4: 6 characters + the still = 7 pictures, so FL2VA from the composed group still."""
    held = MiniMaxH3Adapter().plan(CoreOperation.generate_shot, _multi_request(6))
    assert held.partition == "fl2va" and held.tool_id == "h3.fl2va"
    assert held.fallback_reason == "large_group" and held.extra["route_chosen"] == "large_group_fl2va"
    assert held.extra["pictures"] == ["still"] and held.extra["pictures_requested"] == 7
    assert held.extra["characters_in_shot"] == ["Deb", "Sid", "Nick", "Anna", "Lance", "Kristen"]
    assert len(held.extra["subjects"]) == 6  # nobody is dropped from the subject map
    assert "FL2VA" in held.extra["note"]


def test_large_group_without_a_group_still_is_refused():
    from backend.pipelines.adapters.base import RoutingError

    chars = [_character(n, 1200 + i) for i, n in enumerate(["A", "B", "C", "D", "E", "F", "G"])]
    req = ShotRequest(project_id="p", options={"characters": chars})
    try:
        MiniMaxH3Adapter().plan(CoreOperation.generate_shot, req)
    except RoutingError as exc:
        assert exc.error_code == "group_still_required"
    else:
        raise AssertionError("a large group needs a composed still")


def test_large_group_honours_the_fl2va_override_and_note_helper():
    from backend.pipelines.adapters.h3 import large_group_note

    held = MiniMaxH3Adapter().plan(CoreOperation.generate_shot, _multi_request(6, multi_character_route="fl2va"))
    assert held.extra["route_chosen"] == "fl2va"
    assert large_group_note(5) is None and large_group_note(1) is None
    note = large_group_note(9, has_still=False)
    assert note["code"] == "large_group_fl2va" and note["pictures"] == 10 and "group still" in note["message"]


def test_multi_character_memory_failure_suggests_fl2va_and_does_not_fall_back():
    import types

    from backend.tasks import h3_tasks

    class _Session:
        def commit(self):
            pass

    job = types.SimpleNamespace(route_trace={"tool_id": "h3.ref2va.multi_character"}, status="running",
                                error_code=None, error_msg=None, completed_at=None)
    result = h3_tasks._fail(_Session(), job, None, "insufficient_memory", "insufficient_memory: stage x needs 30 GB")
    assert result == {"status": "failed", "error_code": "insufficient_memory"}
    assert job.status == "failed" and "multi_character_route=fl2va" in job.error_msg
    assert job.route_trace["suggested_route"] == "fl2va" and job.route_trace["tool_id"] == "h3.ref2va.multi_character"
    plain = types.SimpleNamespace(route_trace={"tool_id": "h3.fl2va"}, status="running", error_code=None,
                                  error_msg=None, completed_at=None)
    h3_tasks._fail(_Session(), plain, None, "insufficient_vram", "oom")
    assert plain.error_msg == "oom" and "suggested_route" not in plain.route_trace


def test_face_pass_defaults_to_flux_inpaint_and_blocks_a_grown_head():
    plan = plan_face_detail(has_flux_keeper=True, krea_available=False)
    assert plan["route"] == "B" and plan["pipeline"] == "FluxInpaintPipeline"
    assert plan["steps"] == 28 and plan["guidance"] == 3.5
    forced = plan_face_detail(has_flux_keeper=True, krea_available=True)
    assert forced["route"] == "B" and forced["krea_requested"] is True
    assert face_pass_auto_accept(100, 104) is True
    assert face_pass_auto_accept(100, 106) is False
    assert is_excluded_identity_lora("krea2_identity_edit_v2")


def test_klein_item_edit_does_not_load_loras_or_start_the_face_pass():
    plan = plan_klein_item_edit(
        prompt="remove the hat", canvas_w=1344, canvas_h=768, source_asset_id="still-1",
        character_names=["Deb"], face_boxes=[{"x": 400, "y": 80, "width": 200, "height": 240}])
    trace = plan["route_trace"]
    assert trace["operation"] == "item_edit" and trace["model"] == "flux_3_image_klein"
    assert trace["face_detail_pass"] is False and trace["character_loras"] == "not_loaded"
    assert trace["lora_stack"] == [] and trace["protect_faces"] is True
    assert (trace["width"], trace["height"]) == (1360, 768)
    assert trace["resize"]["crop_left"] == 8 and trace["resize"]["crop_right"] == 8
    assert trace["resize"]["crop_top"] == 0 and trace["likeness_checks"] == ["head_size", "face_similarity"]
    image = Image.new("RGB", (1360, 768), (1, 2, 3))
    fitted = apply_center_downscale(image, 1344, 768)
    assert fitted.size == (1344, 768)


def test_klein_pads_to_its_whitelist_and_blocks_when_no_face_is_found(tmp_path):
    from backend.klein_edit import assess_likeness, pad_to_generate_size, stage_item_edit_inputs

    still = Image.new("RGB", (1344, 768), (40, 50, 60))
    resize = {"source_width": 1360, "source_height": 768, "canvas_width": 1344, "canvas_height": 768,
              "crop_left": 8, "crop_right": 8, "crop_top": 0, "crop_bottom": 0}
    padded = pad_to_generate_size(still, resize)
    assert padded.size == (1360, 768)
    assert padded.getpixel((8, 10)) == (40, 50, 60)
    staged = stage_item_edit_inputs(
        still, resize, [{"x": 100, "y": 80, "width": 40, "height": 50}], True, str(tmp_path))
    mask = Image.open(staged["mask_image_path"])
    assert mask.size == (1360, 768)
    assert mask.getpixel((100 + 8 + 20, 80 + 25)) == 0
    assert mask.getpixel((4, 4)) == 255
    blocked = assess_likeness(still, still, [], "before", "after")
    assert blocked["auto_accept"] is False and blocked["reasons"] == ["faces_not_detected"]
    assert blocked["show_both_versions"] is True


def test_protect_faces_mask_excludes_the_face_and_likeness_can_block():
    mask = protect_faces_mask((100, 100), [{"x": 40, "y": 40, "width": 20, "height": 20}], margin=0)
    assert mask.getpixel((50, 50)) == 0
    assert mask.getpixel((10, 10)) == 255
    before = Image.new("L", (64, 64), 20)
    after = Image.new("L", (64, 64), 20)
    assert face_similarity(before, after) > 0.99
    same = review_item_edit(head_before=100, head_after=104, similarity=0.99,
                            before_asset_id="a", after_asset_id="b")
    assert same["auto_accept"] is True and same["show_both_versions"] is False
    grown = review_item_edit(head_before=100, head_after=106, similarity=0.99,
                             before_asset_id="a", after_asset_id="b")
    assert grown["auto_accept"] is False and "head_size" in grown["reasons"]
    assert grown["show_both_versions"] is True
    assert grown["versions"] == {"before": "a", "after": "b"}
    unlike = review_item_edit(head_before=100, head_after=100, similarity=0.2,
                              before_asset_id="a", after_asset_id="b")
    assert unlike["auto_accept"] is False and unlike["reasons"] == ["face_similarity"]


def test_gpu_preflight_blocks_a_foreign_process_and_ignores_a_missing_smi():
    text = "4242, ollama, 6144\n7, python, 800\n"
    apps = parse_compute_apps(text)
    try:
        check_gpu_preflight(runner=lambda: text, own_pids={7})
    except GpuBusyExternal as exc:
        assert exc.error_code == "gpu_busy_external"
        assert exc.processes[0]["process_name"] == "ollama" and exc.processes[0]["used_memory_mib"] == 6144
    else:
        raise AssertionError("6 GB held by another process must block the job")
    assert check_gpu_preflight(runner=lambda: "", own_pids=set()) == []
    assert len(apps) == 2


def test_worker_renders_a_multi_character_shot_from_the_scene_and_portraits():
    import types

    from backend.engines import h3_worker

    calls = {}
    stub = types.SimpleNamespace(
        metrics={}, asset_path=lambda a: f"/assets/{a}", _voice=lambda r: [],
        _refs=lambda items: (list(items), [k for k, _ in items]),
        _render=lambda trace, request, prompt, **kw: calls.update(prompt=prompt, refs=kw["refs"], frames=kw["frames"])
        or ("/out/multi.mp4", None),
        _many=lambda request, one: [one(7)])
    request = _multi_request()
    request.prompt, request.frames = "They toast.", 124
    trace = MiniMaxH3Adapter().plan(CoreOperation.generate_shot, request)
    files = h3_worker.H3Worker._multi_character(stub, request, trace)
    assert files == ["/out/multi.mp4"]
    assert [p for _, p in calls["refs"]] == ["/assets/still", "/assets/portrait-Deb", "/assets/portrait-Sid",
                                            "/assets/portrait-Nick", "/assets/ref"]
    assert stub.metrics["multi_character_pictures"] == 5
