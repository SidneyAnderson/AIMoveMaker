"""Import Model: pipeline stages with a stub runtime, and the API rules (v1.4 A6.7 acceptance criteria)."""
import json
import os
import time

import numpy as np
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.importer import pipeline
from backend.models.lora_registry import LoRARegistry
from backend.models.model_import import ModelImport
from backend.models.model_registry import ModelRegistry
from backend.models.project import Project
from backend.models.project_member import ProjectMember
from backend.tests.conftest import act_as, make_user, seed_h3_pack
from backend.tests.unit.test_services.test_library_scan import T, write_safetensors


def _err(resp) -> str:
    return resp.json()["detail"]["error_code"]


class FakeAudio:
    def float(self):
        return self

    def isfinite(self):
        return self

    def all(self):
        return True


class FakeOut:
    def __init__(self, frames=124, peak=24.8, flat=False):
        rng = np.random.default_rng(0)
        self.frames = [np.zeros((4, 4, 3)) if flat else rng.random((4, 4, 3)) for _ in range(frames)]
        self.audio, self.sample_rate, self.seconds = FakeAudio(), 32000, 12.0
        self.peak_reserved_gb, self.peak_allocated_gb, self.stage_notes = peak, peak - 1, []


def fake_runtime(out_kwargs=None, log=None):
    class Runtime:
        def __init__(self, ckpts):
            self.ckpts = ckpts
            if log is not None:
                log.append(ckpts)

        def load(self):
            return 5.0

        def set_loras(self, loras):
            return {"lora0": 312}

        def render(self, prompt, **kw):
            return FakeOut(**(out_kwargs or {}))

        @staticmethod
        def save_mp4(out, path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "wb").write(b"mp4")

        def unload(self):
            pass

    return Runtime


@pytest.fixture
def lib(tmp_path, monkeypatch):
    root = tmp_path / "library_root"
    root.mkdir()
    s = get_settings()
    monkeypatch.setattr(s, "LIBRARY_ALLOWED_ROOTS", str(root))
    monkeypatch.setattr(s, "IMPORT_STAGING_DIR", str(tmp_path / "staging"))
    monkeypatch.setattr(s, "LIBRARY_STORAGE_DIR", str(tmp_path / "library_storage"))
    monkeypatch.setattr(s, "STORAGE_BASE_PATH", str(tmp_path / "storage"))
    return root


def _old(path):
    t = time.time() - 3600
    os.utime(path, (t, t))


def h3_lora(path, metadata: dict | None = None):
    """A small real musubi-tuner (`lora_unet_`) H3 LoRA. Metadata carries the file name so each test file has its own
    bytes (the importer dedups by hash)."""
    import torch
    from safetensors.torch import save_file

    g = torch.Generator().manual_seed(time.time_ns() % (2 ** 31))  # distinct weights: the converted file is deduped
    save_file({"lora_unet_blocks_0_attn_qkv_proj.lora_down.weight": torch.randn(4, 64, generator=g),
               "lora_unet_blocks_0_attn_qkv_proj.lora_up.weight": torch.randn(192, 4, generator=g),
               "lora_unet_token_refiner_blocks_0_mlp_fc1.lora_down.weight": torch.randn(4, 64, generator=g),
               "lora_unet_token_refiner_blocks_0_mlp_fc1.lora_up.weight": torch.randn(256, 4, generator=g)},
              str(path), metadata={"name": f"{path.name}-{time.time_ns()}", **(metadata or {})})


async def _engineer(db_session):
    admin = await make_user(db_session)
    eng = await make_user(db_session, role="user")
    p = Project(title="P", created_by=admin.id, fps=24, resolution_w=1024, resolution_h=576)
    db_session.add(p)
    await db_session.flush()
    db_session.add(ProjectMember(project_id=p.id, user_id=eng.id, role="engineer", assigned_by=admin.id))
    await db_session.commit()
    return admin, eng


def _sync(test_engine):
    return Session(create_engine(str(test_engine.url).replace("+aiosqlite", "")))


@pytest.mark.asyncio
async def test_lora_import_end_to_end(client, db_session, test_engine, lib, tmp_path, monkeypatch, dispatched):
    admin, eng = await _engineer(db_session)
    await seed_h3_pack(db_session, admin, tmp_path / "h3", monkeypatch)
    src = lib / "insta.safetensors"
    h3_lora(src)

    act_as(eng)
    resp = await client.post("/api/models/imports", json={"source": "local", "local_path": str(src)})
    assert resp.status_code == 202, resp.text
    iid = resp.json()["import_id"]
    assert dispatched[-1]["task"] == "import.run_import" and dispatched[-1]["queue"] == "import_cpu"

    gate_calls = []
    with _sync(test_engine) as s:
        assert pipeline.run_import(s, iid, dispatch=gate_calls.append) == "safety_gate"
    assert gate_calls == [iid]
    view = (await client.get(f"/api/models/imports/{iid}")).json()
    assert view["detected_layout"] == "lora" and view["header"]["lora"]["key_layout"] == "kohya"
    resp = await client.post(f"/api/models/imports/{iid}/disposition", json={"action": "delete"})
    assert resp.status_code == 409 and _err(resp) == "safety_gate_not_passed"  # gate not run yet

    used = []
    with _sync(test_engine) as s:
        assert pipeline.run_safety_gate(s, iid, runtime_factory=fake_runtime(log=used)) is True
    assert used[0].partition == "fl2va" and used[0].transformer_ckpt.endswith("turbo4/modelopt_nvfp4.pth")
    view = (await client.get(f"/api/models/imports/{iid}")).json()
    assert view["status"] == "awaiting_disposition" and view["gate_passed"] and view["disposition_available"]
    lora = (await db_session.execute(select(LoRARegistry).where(LoRARegistry.id == view["lora_id"]))).scalar_one()
    assert (lora.visibility, lora.owner_id, lora.core_video_model, lora.key_layout) == ("user", eng.id,
                                                                                      "minimax_h3", "kohya")
    assert str(src) != lora.storage_path and src.exists()  # library copy; original untouched

    other = await make_user(db_session, role="user")
    await db_session.commit()
    act_as(other)
    assert (await client.get(f"/api/models/imports/{iid}")).status_code == 404
    act_as(eng)
    resp = await client.post(f"/api/models/imports/{iid}/disposition", json={"action": "delete"})
    assert resp.status_code == 200 and resp.json()["status"] == "registered"
    assert not src.exists()
    await db_session.refresh(lora)
    assert lora.original_disposition == "deleted"
    resp = await client.post(f"/api/models/imports/{iid}/disposition", json={"action": "delete"})
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_gate_failure_keeps_original(client, db_session, test_engine, lib, tmp_path, monkeypatch):
    admin, eng = await _engineer(db_session)
    await seed_h3_pack(db_session, admin, tmp_path / "h3", monkeypatch)
    src = lib / "flat.safetensors"
    h3_lora(src)
    act_as(eng)
    iid = (await client.post("/api/models/imports", json={"source": "local", "local_path": str(src)})).json()[
        "import_id"]
    with _sync(test_engine) as s:
        pipeline.run_import(s, iid)
        artifact = s.get(ModelImport, iid).artifact_path
        assert pipeline.run_safety_gate(s, iid, runtime_factory=fake_runtime({"flat": True})) is False
    view = (await client.get(f"/api/models/imports/{iid}")).json()
    assert (view["status"], view["error_code"], view["gate_passed"]) == ("failed", "safety_gate_failed", False)
    assert src.exists() and not os.path.exists(artifact)  # IMPORT-11
    resp = await client.post(f"/api/models/imports/{iid}/disposition", json={"action": "delete"})
    assert resp.status_code == 409 and _err(resp) == "safety_gate_not_passed"

    # Over the VRAM line also fails the gate
    iid2 = (await client.post("/api/models/imports", json={"source": "local", "local_path": str(src)})).json()[
        "import_id"]
    with _sync(test_engine) as s:
        assert pipeline.run_import(s, iid2) == "safety_gate"
        assert pipeline.run_safety_gate(s, iid2, runtime_factory=fake_runtime({"peak": 29.5})) is False
        assert "peak VRAM 29.5" in s.get(ModelImport, iid2).gate_log


@pytest.mark.asyncio
async def test_duplicate_artifact_is_refused(client, db_session, test_engine, lib, tmp_path, monkeypatch):
    admin, eng = await _engineer(db_session)
    await seed_h3_pack(db_session, admin, tmp_path / "h3", monkeypatch)
    src = lib / "dup.safetensors"
    h3_lora(src)
    act_as(eng)
    ids = [(await client.post("/api/models/imports", json={"source": "local", "local_path": str(src)})).json()[
        "import_id"] for _ in range(2)]
    with _sync(test_engine) as s:
        pipeline.run_import(s, ids[0])
        assert pipeline.run_safety_gate(s, ids[0], runtime_factory=fake_runtime()) is True
        assert pipeline.run_import(s, ids[1]) == "failed"
        assert s.get(ModelImport, ids[1]).error_code == "duplicate_model"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,code", [("packed", "conversion_failed"), ("quant", "conversion_failed"),
                                       ("other_lora", "lora_architecture_mismatch")])
async def test_unsupported_sources_fail_closed(client, db_session, test_engine, lib, kind, code):
    admin, eng = await _engineer(db_session)
    src = lib / f"{kind}.safetensors"
    if kind == "packed":
        write_safetensors(src, {"blocks.0.attn.qkv_proj.weight": T([21504, 5376]), "adaln_basis": T([8, 2688])},
                          {"converted_from": "diffusers MiniMax-H3 transformer"})
    elif kind == "quant":
        # A pruned int8 ConvRot checkpoint: dequantizable, but the pruned AdaLN expansion is not verified (R2).
        write_safetensors(src, {"blocks.0.attn.qkv_proj.weight": T([1, 1], "I8"),
                                "blocks.0.attn.qkv_proj.weight_scale": T([1, 1], "F32"),
                                "adaln_t_table": T([1025, 8], "F32")},
                          {"h3_native_hq.topology": "bf16_edges_int8_interiors"})
    else:
        write_safetensors(src, {"lora_unet_down_blocks_0_attentions_0_proj_in.lora_down.weight": T([8, 320])})
    act_as(eng)
    iid = (await client.post("/api/models/imports", json={"source": "local", "local_path": str(src)})).json()[
        "import_id"]
    with _sync(test_engine) as s:
        assert pipeline.run_import(s, iid) == "failed"
    view = (await client.get(f"/api/models/imports/{iid}")).json()
    assert view["error_code"] == code and src.exists()
    if kind == "quant":
        assert "pruned" in (view.get("error_msg") or view.get("gate_log") or json.dumps(view))


@pytest.mark.asyncio
async def test_generator_import_quantizes_and_registers(client, db_session, test_engine, lib, tmp_path,
                                                        monkeypatch):
    admin, eng = await _engineer(db_session)
    await seed_h3_pack(db_session, admin, tmp_path / "h3", monkeypatch)
    comp = lib / "eros" / "transformer"
    comp.mkdir(parents=True)
    (comp / "config.json").write_text("{}")
    write_safetensors(comp / "diffusion_pytorch_model.safetensors",
                      {"transformer_blocks.0.attn.to_q.weight": T([5376, 5376])})

    def fake_quant(model_dir, sub, out):
        out.mkdir(parents=True, exist_ok=True)
        (out / "modelopt_nvfp4.pth").write_bytes(b"nvfp4")
        (out / "manifest.json").write_text(json.dumps({"recipe": "ModelOpt W4A16_NVFP4", "nvfp4_gb": 18.8}))
        assert (model_dir, sub) == (comp.parent, "transformer")
        return {"recipe": "ModelOpt W4A16_NVFP4", "nvfp4_gb": 18.8}

    monkeypatch.setattr(pipeline, "quantize_nvfp4", fake_quant)
    act_as(admin)
    resp = await client.post("/api/models/imports", json={"source": "local", "local_path": str(comp),
                                                          "name": "eros-max", "target_quant": "nvfp4"})
    iid = resp.json()["import_id"]
    with _sync(test_engine) as s:
        assert pipeline.run_import(s, iid) == "safety_gate"
        assert pipeline.run_safety_gate(s, iid, runtime_factory=fake_runtime()) is True
    view = (await client.get(f"/api/models/imports/{iid}")).json()
    row = (await db_session.execute(select(ModelRegistry).where(ModelRegistry.id == view["model_id"]))).scalar_one()
    assert (row.visibility, row.quant_format, row.h3_partition, row.fits_target_vram, row.layout) == (
        "global", "nvfp4", "fl2va", True, "standard_diffusers")
    assert row.original_disposition == "pending" and row.storage_path.startswith(str(tmp_path / "library_storage"))

    dest = lib / "archive"
    resp = await client.post(f"/api/models/imports/{iid}/disposition",
                             json={"action": "keep_move", "destination_path": str(dest)})
    assert resp.status_code == 200 and (dest / "transformer").is_dir() and not comp.exists()
    await db_session.refresh(row)
    assert row.original_disposition == "kept_moved"


@pytest.mark.asyncio
async def test_import_api_rules(client, db_session, lib, tmp_path):
    admin, eng = await _engineer(db_session)
    creative = await make_user(db_session, role="user")
    await db_session.commit()
    src = lib / "x.safetensors"
    h3_lora(src)
    act_as(creative)
    resp = await client.post("/api/models/imports", json={"source": "local", "local_path": str(src)})
    assert resp.status_code == 403 and _err(resp) == "insufficient_role"  # IMPORT-01
    act_as(eng)
    resp = await client.post("/api/models/imports", json={"source": "local", "local_path": str(tmp_path / "x")})
    assert resp.status_code == 422 and _err(resp) == "path_traversal"
    resp = await client.post("/api/models/imports", json={"source": "local", "local_path": str(src),
                                                          "target_quant": "fp8"})
    assert resp.status_code == 422
    resp = await client.post("/api/models/imports", json={"source": "civitai"})
    assert resp.status_code == 422 and _err(resp) == "civitai_not_found"
    resp = await client.post("/api/models/imports", json={"source": "civitai",
                                                          "civitai_url": "https://civitai.com/models/1"})
    assert resp.status_code == 202


@pytest.mark.asyncio
async def test_int8_convrot_checkpoint_converts_then_quantizes(client, db_session, test_engine, lib, tmp_path,
                                                                monkeypatch):
    """Dec 7, 2026: a ComfyUI int8 ConvRot H3 checkpoint is converted (not rejected) and keeps its original."""
    from backend.tests.unit.test_services.test_comfy_quant import _comfy_checkpoint

    admin, eng = await _engineer(db_session)
    await seed_h3_pack(db_session, admin, tmp_path / "h3", monkeypatch)
    h3 = tmp_path / "h3dir"
    (h3 / "transformer").mkdir(parents=True)
    (h3 / "transformer" / "config.json").write_text("{}")
    monkeypatch.setattr(get_settings(), "H3_MODEL_DIR", str(h3))
    src = lib / "minimax_h3_fl2va_int8_convrot.safetensors"
    _comfy_checkpoint(src)
    seen = {}

    def fake_quant(model_dir, sub, out):
        seen["files"] = sorted(p.name for p in (model_dir / sub).iterdir())
        out.mkdir(parents=True, exist_ok=True)
        (out / "modelopt_nvfp4.pth").write_bytes(b"nvfp4")
        return {"recipe": "ModelOpt W4A16_NVFP4"}

    monkeypatch.setattr(pipeline, "quantize_nvfp4", fake_quant)
    act_as(admin)
    iid = (await client.post("/api/models/imports", json={"source": "local", "local_path": str(src),
                                                           "name": "int8", "target_quant": "nvfp4"})).json()["import_id"]
    with _sync(test_engine) as s:
        assert pipeline.run_import(s, iid) == "safety_gate"
        imp = s.get(ModelImport, iid)
        prov = imp.source_metadata["provenance"]
        assert imp.detected_layout == "comfyui_quant" and prov["lossy"] is True and prov["dequantized_layers"] == 4
        assert pipeline.run_safety_gate(s, iid, runtime_factory=fake_runtime()) is True
        row = s.get(ModelRegistry, s.get(ModelImport, iid).model_id)
        assert "LOSSY" in row.lora_compatibility_notes and row.source_layout == "comfyui_quant"
    assert "config.json" in seen["files"] and "diffusion_pytorch_model.safetensors.index.json" in seen["files"]
    assert src.exists()


@pytest.mark.asyncio
async def test_safety_gate_reports_live_progress(client, db_session, test_engine, lib, tmp_path, monkeypatch):
    """December 8, 2026: the gate sat on one label for minutes. It now reports a stage, the render's denoise steps
    (70 to 95 percent) and a final check, through the job reporter the Celery task makes current."""
    from backend.services.job_progress import job_progress, report_step

    admin, eng = await _engineer(db_session)
    await seed_h3_pack(db_session, admin, tmp_path / "h3", monkeypatch)
    src = lib / "progress.safetensors"
    h3_lora(src)
    act_as(eng)
    iid = (await client.post("/api/models/imports", json={"source": "local", "local_path": str(src)})).json()["import_id"]
    with _sync(test_engine) as s:
        assert pipeline.run_import(s, iid, dispatch=lambda _i: None) == "safety_gate"

    base = fake_runtime()

    class SteppingRuntime(base):
        def render(self, prompt, **kw):
            for k in (1, 2, 3):  # what the H3 runtime's modular step hook does during the denoise
                report_step(k, 3, stage="denoising")
            return super().render(prompt, **kw)

    writes = []
    with _sync(test_engine) as s:
        job_id = s.get(ModelImport, iid).job_id
        with job_progress(job_id, heartbeat=False, db_writer=writes.append, publisher=lambda _p: None):
            assert pipeline.run_safety_gate(s, iid, runtime_factory=SteppingRuntime) is True

    stages = [w.get("progress_stage") for w in writes]
    assert stages[0] == "Safety gate: test load"
    assert "Safety gate: test render" in stages
    assert "Safety gate: denoising" in stages
    assert stages[-1] == "Safety gate: checking the render"
    steps = [(w["current_step"], w["total_steps"], w["progress_pct"]) for w in writes
             if w.get("progress_stage") == "Safety gate: denoising"]
    assert steps == [(1, 3, 78), (2, 3, 87), (3, 3, 95)]
    pcts = [w["progress_pct"] for w in writes]
    assert pcts == sorted(pcts) and pcts[-1] == 96


@pytest.mark.asyncio
async def test_huggingface_lora_import_end_to_end(client, db_session, test_engine, lib, tmp_path, monkeypatch,
                                                  dispatched):
    """IMPORT-02: a Hugging Face file link enters the same pipeline: download into staging, convert, gate, register
    with the repository's name, trigger words and card text; the staged download is the original to dispose of."""
    import hashlib

    import httpx
    import respx

    admin, eng = await _engineer(db_session)
    await seed_h3_pack(db_session, admin, tmp_path / "h3", monkeypatch)
    made = tmp_path / "made.safetensors"
    h3_lora(made)
    body = made.read_bytes()
    act_as(eng)
    for bad, code in (({"source": "huggingface"}, "hf_not_found"),
                      ({"source": "huggingface", "hf_url": "https://huggingface.co/datasets/a/b"}, "hf_not_found")):
        resp = await client.post("/api/models/imports", json=bad)
        assert resp.status_code == 422 and _err(resp) == code
    url = "https://huggingface.co/someone/neon-h3-lora/blob/main/pytorch_lora_weights.safetensors"
    resp = await client.post("/api/models/imports", json={"source": "huggingface", "hf_url": url})
    assert resp.status_code == 202, resp.text
    iid = resp.json()["import_id"]

    with respx.mock:
        respx.get("https://huggingface.co/api/models/someone/neon-h3-lora/revision/main").mock(
            return_value=httpx.Response(200, json={
                "id": "someone/neon-h3-lora", "sha": "c0ffee", "gated": False, "tags": ["lora"],
                "cardData": {"base_model": "MiniMaxAI/MiniMax-H3", "instance_prompt": "N30N"},
                "siblings": [{"rfilename": "README.md", "size": 40},
                             {"rfilename": "pytorch_lora_weights.safetensors", "size": len(body),
                              "lfs": {"sha256": hashlib.sha256(body).hexdigest(), "size": len(body)}}]}))
        respx.get("https://huggingface.co/someone/neon-h3-lora/resolve/c0ffee/README.md").mock(
            return_value=httpx.Response(200, text="# Neon\nA neon city look for H3 shots."))
        respx.get("https://huggingface.co/someone/neon-h3-lora/resolve/c0ffee/pytorch_lora_weights.safetensors").mock(
            return_value=httpx.Response(200, content=body))
        with _sync(test_engine) as s:
            assert pipeline.run_import(s, iid, dispatch=lambda _: None) == "safety_gate"
            staged = s.get(ModelImport, iid).local_path
    assert staged.startswith(str(tmp_path / "staging"))
    with _sync(test_engine) as s:
        assert pipeline.run_safety_gate(s, iid, runtime_factory=fake_runtime()) is True
    view = (await client.get(f"/api/models/imports/{iid}")).json()
    assert view["source"] == "huggingface" and view["huggingface"]["repo_id"] == "someone/neon-h3-lora"
    assert view["huggingface"]["sha"] == "c0ffee" and view["detected_layout"] == "lora"
    lora = (await db_session.execute(select(LoRARegistry).where(LoRARegistry.id == view["lora_id"]))).scalar_one()
    assert lora.name.startswith("neon-h3-lora-") and lora.trigger_words == ["N30N"]
    assert lora.source_url == url and "Hugging Face" in lora.description and "neon city look" in lora.description
    assert lora.rating_source == "unknown"  # no Civitai card or domain: the app asks the user
    resp = await client.post(f"/api/models/imports/{iid}/disposition", json={"action": "delete"})
    assert resp.status_code == 200 and not os.path.exists(staged)


@pytest.mark.asyncio
async def test_huggingface_import_fails_with_the_repo_error(client, db_session, test_engine, lib, tmp_path,
                                                            monkeypatch):
    import httpx
    import respx

    admin, eng = await _engineer(db_session)
    act_as(eng)
    iid = (await client.post("/api/models/imports", json={"source": "huggingface", "hf_url": "gated/model"})).json()[
        "import_id"]
    with respx.mock:
        respx.get("https://huggingface.co/api/models/gated/model/revision/main").mock(
            return_value=httpx.Response(200, json={"id": "gated/model", "sha": "1", "gated": "auto", "siblings": [
                {"rfilename": "w.safetensors", "size": 10}]}))
        respx.get("https://huggingface.co/gated/model/resolve/1/w.safetensors").mock(
            return_value=httpx.Response(403, headers={"x-error-code": "GatedRepo"}))
        with _sync(test_engine) as s:
            assert pipeline.run_import(s, iid) == "failed"
    view = (await client.get(f"/api/models/imports/{iid}")).json()
    assert view["error_code"] == "hf_gated" and "license" in view["gate_log"]
    assert not list((tmp_path / "staging").rglob("*.part"))
