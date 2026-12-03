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
