"""Fixes from the first real-GPU run of v1.6 on the owner's RTX 5090 (December 6, 2026) and the C15 routing."""
import json

import pytest

from backend.gpu_preflight import GpuBusyExternal, check_gpu_preflight, parse_compute_apps
from backend.pipelines.image import choose_placement, model_family
from backend.still_routing import plan_plate_or_edit, preferred_model_key

WSL_SMI = "2582, [Not Found], [N/A]\n"   # what nvidia-smi prints for ComfyUI under WSL 2


def _folder(tmp_path, name, index_name, cls):
    d = tmp_path / name
    d.mkdir()
    (d / index_name).write_text(json.dumps({"_class_name": cls}))
    return str(d)


def test_model_family_picks_the_runtime_for_each_pack_model(tmp_path):
    assert model_family(_folder(tmp_path, "flux", "model_index.json", "FluxPipeline")) == "flux"
    assert model_family(_folder(tmp_path, "z", "model_index.json", "ZImagePipeline")) == "zimage"
    assert model_family(_folder(tmp_path, "k", "model_index.json", "Krea2Pipeline")) == "krea2"
    assert model_family(_folder(tmp_path, "klein", "modular_model_index.json",
                                "Flux3DistilledModularPipeline")) == "flux3_modular"
    assert model_family(_folder(tmp_path, "h3i", "model_index.json", "MiniMaxH3ImagePipeline")) == "h3_image"
    assert model_family(str(tmp_path / "missing")) == "sd"


def test_flux_bf16_does_not_fit_beside_the_desktop_so_it_offloads():
    flux = {"transformer": 22.2, "text_encoder_2": 9.1, "text_encoder": 0.23, "vae": 0.16}
    assert choose_placement(flux, free_gb=26.5) == "model_cpu_offload"
    assert choose_placement({"transformer": 11.0, "text_encoder": 8.3, "vae": 0.3}, free_gb=26.5) == "gpu"
    assert choose_placement({"transformer": 40.0}, free_gb=26.5) == "group_offload"


def test_wsl_hidden_process_memory_is_estimated_from_the_card_total():
    apps = parse_compute_apps(WSL_SMI)
    assert len(apps) == 1 and apps[0].used_memory_mib == -1  # kept, not dropped
    with pytest.raises(GpuBusyExternal) as exc:  # ComfyUI with models loaded: 30.3 GB on the card
        check_gpu_preflight(runner=lambda: WSL_SMI, own_pids={1}, card_used_mib=30325, limit_gb=1.5)
    assert exc.value.processes[0]["pid"] == 2582 and exc.value.processes[0]["estimated"] is True
    # After ComfyUI's /free: 5.4 GB is the Windows desktop, inside the host allowance
    assert check_gpu_preflight(runner=lambda: WSL_SMI, own_pids={1}, card_used_mib=5412, limit_gb=1.5) == []


def test_c15_plates_prefer_minimax_h3_image_and_characters_keep_flux():
    assert preferred_model_key(is_edit=False, characters=[]) == "minimax_h3_image"
    assert preferred_model_key(is_edit=True, characters=[]) == "flux_3_image_klein"
    deb = {"name": "Deb", "loras": [{"is_keeper": True, "base_model": "FLUX.1 Dev", "trigger": "DEB"}]}
    assert preferred_model_key(is_edit=False, characters=[deb]) == "flux1_dev"
    plate = plan_plate_or_edit(is_edit=False, canvas_w=1344, canvas_h=768)
    assert plate["machine_key"] == "minimax_h3_image"
    assert (plate["width"], plate["height"]) == (5472, 3072)  # nearest whitelisted 16:9, downscaled to the canvas
    zimage = plan_plate_or_edit(is_edit=False, canvas_w=1344, canvas_h=768, machine_key="z_image_turbo")
    assert (zimage["width"], zimage["height"]) == (1536, 864)


def test_the_apps_own_processes_are_not_foreign(tmp_path, monkeypatch):
    """December 13, 2026: on WSL 2 the API's CUDA context (hidden memory) failed image jobs as gpu_busy_external."""
    import os

    from backend.gpu_preflight import app_pids

    here = tmp_path / "clone"
    here.mkdir()
    elsewhere = tmp_path / "other"
    elsewhere.mkdir()
    proc = tmp_path / "proc"
    for pid, cmd, cwd in ((11, "python uvicorn backend.main:app --port 8000", here),
                          (12, "python -m celery -A backend.celery_app worker -Q gpu_audio", here),
                          (13, "python main.py --listen 8188", here),
                          (14, "python uvicorn backend.main:app", elsewhere)):
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "cmdline").write_bytes(cmd.replace(" ", "\0").encode())
        os.symlink(cwd, proc / str(pid) / "cwd")
    monkeypatch.chdir(here)
    assert app_pids([11, 12, 13, 14, 15], proc_root=str(proc)) == {11, 12}
