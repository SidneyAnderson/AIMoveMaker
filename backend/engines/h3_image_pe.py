"""MiniMax-H3-Image-PE prompt expansion (owner decision, December 15, 2026).

MiniMax-H3-Image expects a detailed English description of the whole image. MiniMax's own API expands every short
prompt first (H3-Image-Context-IR); MiniMaxAI/MiniMax-H3-Image-PE is the vendor's local stand-in, a Qwen3.8-27B fine-
tune in ModelOpt NVFP4 (17.9 GB). On the owner's RTX 5090 (December 14, 2026) a one-line harbour prompt rendered flat
and generic; the same line expanded by this model, or written out by hand, rendered with rich detail at the same seed.

The expander runs the way the vendor documents it: an SGLang server (`sglang serve`, sglang 0.5.23, xgrammar) in its
own venv (.venvs/pe), started as a subprocess of the image worker, sent the vendor's request (system prompt, task
prompt, sampling parameters and JSON schema from the PE folder's prompt/t2i/), and stopped before the image model
loads, so one model is on the card at a time. Transformers cannot load this pre-quantized NVFP4 checkpoint yet, and
the vendor's Diffusers blocks repository is not public. No ComfyUI.

Measured on the owner's PC (December 14, 2026): the first server start took 1,074 s (FlashInfer compiles its kernels
once, into ~/.cache/sglang); one expansion took 70 s for 1,014 tokens (678 of them reasoning). FlashInfer's autotune
stalled for over 13 minutes and is turned off.

Standard library only: this module is imported by the image worker, which keeps torch out of the request path.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

PE_FOLDER = "MiniMax-H3-Image-PE"
SERVED_NAME = "MiniMax-H3-Image-PE"
PROMPT_DIR = Path("prompt") / "t2i"
_REPO = Path(__file__).resolve().parents[2]
# Files that must be in the PE folder (the weights index and the vendor's request files).
SENTINELS = ("config.json", "model.safetensors.index.json", "hf_quant_config.json", "prompt/t2i/system_prompt.txt",
             "prompt/t2i/task_prompt.txt", "prompt/t2i/request_params.json")


class PromptExpansionUnavailable(RuntimeError):
    """The expander is not installed here (weights, venv or CUDA toolkit missing)."""


class PromptExpansionFailed(RuntimeError):
    """The expander is installed but did not return a usable description."""


@dataclass
class Expansion:
    caption: str
    aspect_ratio: str
    reasoning_chars: int = 0
    usage: dict = field(default_factory=dict)
    timing_s: dict = field(default_factory=dict)


def _settings(settings=None):
    if settings is None:
        from backend.config import get_settings

        settings = get_settings()
    return settings


def pe_dir(settings=None) -> Path:
    s = _settings(settings)
    if getattr(s, "H3_IMAGE_PE_DIR", ""):
        return Path(os.path.expanduser(s.H3_IMAGE_PE_DIR))
    return Path(s.IMAGE_MODEL_ROOT or "") / PE_FOLDER


def pe_python(settings=None) -> Path | None:
    s = _settings(settings)
    configured = getattr(s, "H3_IMAGE_PE_PYTHON", "")
    cands = [Path(os.path.expanduser(configured))] if configured else [_REPO / ".venvs" / "pe" / "bin" / "python"]
    return next((c for c in cands if c.exists()), None)


def unavailable_reason(settings=None) -> str | None:
    """None when the expander can run here; otherwise what is missing. The app installs and downloads nothing here:
    scripts/install.sh builds .venvs/pe and scripts/download_models.py --models h3-image-pe fetches the weights."""
    s = _settings(settings)
    folder = pe_dir(s)
    missing = [name for name in SENTINELS if not (folder / name).is_file()]
    if missing:
        return f"the MiniMax-H3-Image-PE weights are not in {folder} (missing {missing[0]})"
    python = pe_python(s)
    if python is None or not (python.parent / "sglang").exists():
        return "the prompt expander's Python environment (.venvs/pe with sglang) does not exist; run scripts/install.sh"
    cuda_home = Path(getattr(s, "H3_IMAGE_PE_CUDA_HOME", "") or "")
    if not (cuda_home / "bin" / "nvcc").exists():
        return (f"the CUDA toolkit FlashInfer compiles with is not at {cuda_home} (H3_IMAGE_PE_CUDA_HOME; "
                "install cuda-toolkit-13-0)")
    return None


# Measured December 14, 2026: the card held 31.4 GB with the server up and 8.7 GB held by other programs, so the
# expander took about 22.7 GB at these flags. Below this much free memory it cannot start, and the first start can
# spend 18 minutes compiling before it finds out, so the job checks first.
PE_MEASURED_GB = 22.7


# FlashInfer compiles its FP4 kernels on the first start of each .venvs/pe (the venv path is part of its build file).
# Left to itself ninja runs one job per CPU thread plus two: 16 cicc processes filled the owner's 50 GB of RAM and
# 47 GB of swap (December 16, 2026). Unswapped, one cicc held 5.0 to 5.5 GB, so nine filled the RAM again. Allow one
# job per 8 GB of available memory.
BUILD_GB_PER_JOB = 8.0


def build_jobs(s=None, meminfo: str = "/proc/meminfo") -> int:
    """Parallel compile jobs for FlashInfer's first-start build: H3_IMAGE_PE_BUILD_JOBS when set above 0,
    else one per 8 GB of MemAvailable, between 1 and the CPU count."""
    fixed = int(getattr(s, "H3_IMAGE_PE_BUILD_JOBS", 0) or 0)
    if fixed > 0:
        return fixed
    cpus = os.cpu_count() or 1
    try:
        with open(meminfo, encoding="ascii") as fh:
            kb = next(int(line.split()[1]) for line in fh if line.startswith("MemAvailable:"))
    except (OSError, StopIteration, ValueError, IndexError):
        return min(4, cpus)
    return max(1, min(cpus, int(kb / (1024 * 1024) / BUILD_GB_PER_JOB)))


def gpu_free_gb() -> tuple[float, float] | None:
    """(free, total) GiB on GPU 0 from nvidia-smi, or None when it cannot be read."""
    for exe in ("nvidia-smi", "/usr/lib/wsl/lib/nvidia-smi"):
        try:
            out = subprocess.run([exe, "--query-gpu=memory.free,memory.total", "--format=csv,noheader,nounits",
                                  "-i", "0"], capture_output=True, text=True, timeout=20, check=True).stdout
            free, total = (float(x) / 1024 for x in out.strip().splitlines()[0].split(","))
            return free, total
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            continue
    return None


def memory_shortfall(settings=None, probe=gpu_free_gb) -> str | None:
    """None when the card has room for the expander; otherwise a sentence saying how much is missing."""
    need = float(getattr(_settings(settings), "H3_IMAGE_PE_MIN_FREE_GB", PE_MEASURED_GB + 0.5))
    reading = probe()
    if reading is None or reading[0] >= need:
        return None
    free, total = reading
    return (f"the prompt expander needs about {need:.1f} GB of free GPU memory and {free:.1f} GB of {total:.1f} GB "
            f"is free; other programs hold {total - free:.1f} GB (close them, or turn expansion off for this keyframe)")


def build_request(prompt: str, folder: Path, seed: int | None = None) -> dict:
    """The vendor's request (scripts/expand_prompt.py in the PE repository): system prompt, task prompt with the
    user's request inserted, and the released sampling parameters and JSON schema."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("prompt must be a non-empty string")
    base = Path(folder) / PROMPT_DIR
    system_prompt = (base / "system_prompt.txt").read_text(encoding="utf-8").rstrip("\n")
    template = (base / "task_prompt.txt").read_text(encoding="utf-8")
    body = json.loads((base / "request_params.json").read_text(encoding="utf-8"))
    body.update(model=SERVED_NAME, stream=False, messages=[
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": template.format(prompt.strip())},
    ])
    if seed is not None and seed >= 0:
        body["seed"] = int(seed)
    return body


def parse_response(response: dict, allowed_ratios: list) -> tuple[str, str, int]:
    """(caption, aspect ratio, reasoning characters), checked the way the vendor's client checks them."""
    choices = response.get("choices") if isinstance(response, dict) else None
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise PromptExpansionFailed("expected exactly one response choice")
    choice = choices[0]
    if choice.get("finish_reason") != "stop":
        raise PromptExpansionFailed(f"generation did not finish: finish_reason={choice.get('finish_reason')!r}")
    message = choice.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise PromptExpansionFailed("expected JSON text in message.content")
    try:
        result = json.loads(message["content"])
    except json.JSONDecodeError as exc:
        raise PromptExpansionFailed(f"the answer is not JSON: {exc}") from exc
    if not isinstance(result, dict) or set(result) != {"expanded_caption", "aspect_ratio"}:
        raise PromptExpansionFailed("expected exactly expanded_caption and aspect_ratio")
    caption, ratio = result["expanded_caption"], result["aspect_ratio"]
    if not isinstance(caption, str) or not caption.strip():
        raise PromptExpansionFailed("expanded_caption is empty")
    if ratio not in allowed_ratios:
        raise PromptExpansionFailed(f"unsupported aspect ratio: {ratio!r}")
    return caption.strip(), ratio, len(message.get("reasoning_content") or "")


# Fixed cache sizes (December 15, 2026). Left to itself SGLang sizes its KV and Mamba caches to fill whatever is free
# after the weights: with 3.3 GB held by other programs it took 5.5 GB of KV (89,415 tokens) and 4.7 GB of Mamba state
# (32 slots), left 0 GB for its CUDA graph capture and hung there. One request needs at most the 16k context.
# SGLang 0.5.23 keeps 5 Mamba state slots per running request with the radix cache on (max requests = slots // 5;
# 4 slots refused to start, "resulting max_num_reqs=0"). 10 slots is two requests' worth, about 1.5 GB at the
# measured 145 MB per slot.
MAX_TOTAL_TOKENS = 20480
MAMBA_SLOTS_PER_REQUEST = 5
MAMBA_CACHE_SLOTS = 2 * MAMBA_SLOTS_PER_REQUEST


def server_command(python: Path, folder: Path, port: int, mem_fraction: float) -> list[str]:
    """The vendor's `sglang serve` flags, plus what one request on a shared 32 GB card needs: one running request,
    CUDA graphs for batch 1 only, a 16k context (the task prompt is about 3.6k tokens, the answer at most 4,096),
    caches capped to that one request, and no FlashInfer autotune (it stalled on the owner's PC). Bound to
    127.0.0.1: only the worker talks to it."""
    return [str(python.parent / "sglang"), "serve", "--model-path", str(folder), "--served-model-name", SERVED_NAME,
            "--model-type", "llm", "--reasoning-parser", "qwen3", "--grammar-backend", "xgrammar",
            "--constrained-json-disable-any-whitespace", "--host", "127.0.0.1", "--port", str(port),
            "--mem-fraction-static", f"{mem_fraction:.2f}", "--max-running-requests", "1",
            "--cuda-graph-max-bs-decode", "1", "--cuda-graph-max-bs-prefill", "1", "--context-length", "16384",
            "--max-total-tokens", str(MAX_TOTAL_TOKENS), "--max-mamba-cache-size", str(MAMBA_CACHE_SLOTS),
            "--disable-flashinfer-autotune"]


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _http_json(url: str, body: dict | None, timeout: float):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.status, json.load(response) if body is not None else None


def _tail(path: Path, lines: int = 12) -> str:
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


def _die_with_parent() -> None:
    """Runs in the server process before exec: if the image worker dies (a restart, a crash), the kernel sends the
    server SIGTERM, so an 18 GB model is never left holding the card with nobody to stop it."""
    try:
        import ctypes

        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
    except Exception:  # noqa: BLE001
        pass


def stop_server(proc: subprocess.Popen, grace_s: float = 60.0) -> None:
    """Stop the server and every process it started (its own session), and wait until it is gone, so its GPU
    memory is free before the image model loads."""
    if proc.poll() is not None:
        return
    for sig, wait in ((signal.SIGTERM, grace_s), (signal.SIGKILL, 30.0)):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            return
        try:
            proc.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def expand_prompt(prompt: str, *, seed: int | None = None, settings=None, log_path: str | Path | None = None,
                  on_stage=None, should_stop=None, popen=subprocess.Popen) -> Expansion:
    """Start the expander, expand `prompt`, stop the expander. Raises PromptExpansionUnavailable when it is not
    installed here and PromptExpansionFailed when it is installed but gave no usable answer (or `should_stop()` said
    the job was cancelled while the server started). The server is always stopped, also on failure."""
    s = _settings(settings)
    reason = unavailable_reason(s)
    if reason:
        raise PromptExpansionUnavailable(reason)
    folder, python = pe_dir(s), pe_python(s)
    port = int(getattr(s, "H3_IMAGE_PE_PORT", 30011))
    short = memory_shortfall(s)
    if short:
        raise PromptExpansionFailed(short)
    if _port_in_use(port):
        raise PromptExpansionFailed(f"port {port} is already in use (H3_IMAGE_PE_PORT)")
    body = build_request(prompt, folder, seed)
    ratios = body["response_format"]["json_schema"]["schema"]["properties"]["aspect_ratio"]["enum"]
    cuda_home = str(getattr(s, "H3_IMAGE_PE_CUDA_HOME", ""))
    env = dict(os.environ, CUDA_HOME=cuda_home,
               PATH=os.pathsep.join([f"{cuda_home}/bin", str(python.parent), os.environ.get("PATH", "")]))
    env.setdefault("MAX_JOBS", str(build_jobs(s)))
    log = Path(log_path) if log_path else Path(os.environ.get("TMPDIR", "/tmp")) / f"h3_image_pe_{os.getpid()}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    timing: dict = {}
    t0 = time.monotonic()
    if on_stage:
        on_stage("starting the prompt expander")
    with open(log, "ab") as log_fh:
        proc = popen(server_command(python, folder, port, float(getattr(s, "H3_IMAGE_PE_MEM_FRACTION", 0.9))),
                     stdout=log_fh, stderr=subprocess.STDOUT, env=env, start_new_session=True,
                     preexec_fn=_die_with_parent)
    try:
        deadline = t0 + float(getattr(s, "H3_IMAGE_PE_START_TIMEOUT_S", 1800))
        base = f"http://127.0.0.1:{port}"
        while True:
            if proc.poll() is not None:
                raise PromptExpansionFailed(f"the expander server exited ({proc.returncode}) while starting:\n"
                                            + _tail(log))
            try:
                status, _ = _http_json(f"{base}/health", None, timeout=5)
                if status == 200:
                    break
            except (urllib.error.URLError, OSError, ValueError):
                pass
            if should_stop is not None and should_stop():
                raise PromptExpansionFailed("the job was cancelled while the expander started")
            if time.monotonic() > deadline:
                raise PromptExpansionFailed(f"the expander server was not ready after "
                                            f"{int(time.monotonic() - t0)} s:\n" + _tail(log))
            time.sleep(1.0)
        timing["server_start"] = round(time.monotonic() - t0, 1)
        if on_stage:
            on_stage("expanding the prompt")
        t1 = time.monotonic()
        try:
            _, response = _http_json(f"{base}/v1/chat/completions", body,
                                     timeout=float(getattr(s, "H3_IMAGE_PE_REQUEST_TIMEOUT_S", 1200)))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            raise PromptExpansionFailed(f"the expander refused the request ({exc.code}): {detail}") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise PromptExpansionFailed(f"the expander did not answer: {exc}") from exc
        timing["request"] = round(time.monotonic() - t1, 1)
        caption, ratio, reasoning = parse_response(response, ratios)
        usage = response.get("usage") or {}
    finally:
        t2 = time.monotonic()
        stop_server(proc)
        timing["stop"] = round(time.monotonic() - t2, 1)
        timing["total"] = round(time.monotonic() - t0, 1)
    return Expansion(caption=caption, aspect_ratio=ratio, reasoning_chars=reasoning,
                     usage={k: usage.get(k) for k in ("prompt_tokens", "completion_tokens", "reasoning_tokens")
                            if k in usage}, timing_s=timing)
