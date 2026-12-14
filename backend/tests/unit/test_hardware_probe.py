"""Hardware detection must survive a PyTorch build that aborts on its first CUDA query (first clean install)."""
import subprocess

from backend import hardware_profile as hp


def test_cuda_probe_failure_means_no_gpu_and_no_in_process_query(monkeypatch):
    calls = []

    def crashed(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, 134, "", "free(): invalid pointer")
    hp.cuda_is_safe.cache_clear()
    monkeypatch.setattr("importlib.util.find_spec", lambda name: object() if name == "torch" else None)
    monkeypatch.setattr(subprocess, "run", crashed)
    # If detection went on to import torch in this process after a failed probe, this would raise
    monkeypatch.setitem(__import__("sys").modules, "torch", None)
    info = hp.detect_gpu()
    assert info["has_cuda"] is False and info["device_name"] == "cpu" and info["vram_total_mb"] == 0
    assert hp.get_vram_info() == {"total_mb": 0, "free_mb": 0, "used_mb": 0}
    assert len(calls) == 1 and "torch.cuda.is_available()" in calls[0][-1]     # asked once, in a child process
    hp.cuda_is_safe.cache_clear()


def test_no_torch_installed_is_not_probed(monkeypatch):
    hp.cuda_is_safe.cache_clear()
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not probe")))
    assert hp.cuda_is_safe() is False and hp.detect_gpu()["has_cuda"] is False
    hp.cuda_is_safe.cache_clear()


def test_detection_runs_in_a_child_and_never_opens_cuda_here(monkeypatch):
    """December 13, 2026: a CUDA context left in the API was counted as a foreign GPU process on WSL 2."""
    import json

    calls = []

    def child(args, **kw):
        calls.append(args)
        if "nvidia-smi" in args[0]:
            return subprocess.CompletedProcess(args, 0, "32607, 30000\n", "")
        if "mem_get_info" in args[-1]:
            return subprocess.CompletedProcess(args, 0, json.dumps({
                "has_cuda": True, "device_count": 1, "device_name": "NVIDIA GeForce RTX 5090",
                "compute_capability": [12, 0], "vram_total_mb": 32607, "vram_free_mb": 30000}) + "\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")
    hp.cuda_is_safe.cache_clear()
    monkeypatch.setattr("importlib.util.find_spec", lambda name: object() if name == "torch" else None)
    monkeypatch.setattr(subprocess, "run", child)
    monkeypatch.setitem(__import__("sys").modules, "torch", None)  # importing torch here would raise
    info = hp.detect_gpu()
    assert info["has_cuda"] is True and info["compute_capability"] == (12, 0) and info["vram_total_mb"] == 32607
    assert hp.get_vram_info() == {"total_mb": 32607, "free_mb": 30000, "used_mb": 2607}
    hp.cuda_is_safe.cache_clear()
