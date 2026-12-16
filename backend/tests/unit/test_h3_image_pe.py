"""MiniMax-H3-Image-PE prompt expansion (December 15, 2026): the request, the answer checks, the server lifecycle and
how the image job uses it. No GPU and no SGLang here: the server process and its HTTP answers are faked."""
import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from backend.engines import h3_image_pe as pe

SCHEMA = {"type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "object", "properties": {
    "expanded_caption": {"type": "string"}, "aspect_ratio": {"type": "string", "enum": ["1:1", "16:9", "9:16"]}}}}}


def _pe_folder(tmp_path):
    folder = tmp_path / "image" / "MiniMax-H3-Image-PE"
    (folder / "prompt" / "t2i").mkdir(parents=True)
    for name in ("config.json", "model.safetensors.index.json", "hf_quant_config.json"):
        (folder / name).write_text("{}")
    (folder / "prompt" / "t2i" / "system_prompt.txt").write_text("You expand prompts.\n")
    (folder / "prompt" / "t2i" / "task_prompt.txt").write_text("Request: {}\nAnswer in JSON.")
    (folder / "prompt" / "t2i" / "request_params.json").write_text(json.dumps(
        {"temperature": 1.0, "top_p": 0.95, "max_tokens": 4096, "response_format": SCHEMA}))
    return folder


def _settings(tmp_path, **kw):
    python = tmp_path / "pe" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    (python.parent / "sglang").write_text("")
    cuda = tmp_path / "cuda-13.0"
    (cuda / "bin").mkdir(parents=True)
    (cuda / "bin" / "nvcc").write_text("")
    base = dict(IMAGE_MODEL_ROOT=str(tmp_path / "image"), H3_IMAGE_PE_DIR="", H3_IMAGE_PE_PYTHON=str(python),
                H3_IMAGE_PE_CUDA_HOME=str(cuda), H3_IMAGE_PE_PORT=30011, H3_IMAGE_PE_MEM_FRACTION=0.9,
                H3_IMAGE_PE_START_TIMEOUT_S=30, H3_IMAGE_PE_REQUEST_TIMEOUT_S=30)
    base.update(kw)
    return SimpleNamespace(**base)


def _answer(caption="A wide harbour at dusk, " * 20, ratio="16:9", finish="stop"):
    return {"choices": [{"finish_reason": finish, "message": {
        "content": json.dumps({"expanded_caption": caption, "aspect_ratio": ratio}),
        "reasoning_content": "thinking" * 10}}], "usage": {"prompt_tokens": 3559, "completion_tokens": 1014}}


def test_the_request_is_the_vendors(tmp_path):
    folder = _pe_folder(tmp_path)
    body = pe.build_request("  a harbour  ", folder, seed=1213)
    assert body["model"] == pe.SERVED_NAME and body["stream"] is False and body["seed"] == 1213
    assert body["messages"][0] == {"role": "system", "content": "You expand prompts."}
    assert body["messages"][1]["content"] == "Request: a harbour\nAnswer in JSON."
    assert body["temperature"] == 1.0 and body["response_format"] == SCHEMA
    assert "seed" not in pe.build_request("x", folder, seed=-1)
    with pytest.raises(ValueError):
        pe.build_request("   ", folder)


def test_answers_are_checked_like_the_vendor_client():
    caption, ratio, reasoning = pe.parse_response(_answer(), ["16:9"])
    assert caption.startswith("A wide harbour") and ratio == "16:9" and reasoning == 80
    for bad in (_answer(finish="length"), _answer(ratio="2:1"), _answer(caption="  "), {"choices": []},
                {"choices": [{"finish_reason": "stop", "message": {"content": "not json"}}]}):
        with pytest.raises(pe.PromptExpansionFailed):
            pe.parse_response(bad, ["16:9"])


def test_unavailable_names_what_is_missing(tmp_path):
    s = _settings(tmp_path)
    assert "MiniMax-H3-Image-PE weights" in pe.unavailable_reason(s)
    _pe_folder(tmp_path)
    assert pe.unavailable_reason(s) is None
    assert "Python environment" in pe.unavailable_reason(_settings(tmp_path / "b", H3_IMAGE_PE_PYTHON=str(tmp_path / "none"),
                                                                    IMAGE_MODEL_ROOT=str(tmp_path / "image")))
    s.H3_IMAGE_PE_CUDA_HOME = str(tmp_path / "no-cuda")
    assert "CUDA toolkit" in pe.unavailable_reason(s)
    with pytest.raises(pe.PromptExpansionUnavailable):
        pe.expand_prompt("a harbour", settings=s)


def test_the_server_is_local_single_request_and_without_autotune(tmp_path):
    cmd = pe.server_command(tmp_path / "bin" / "python", tmp_path / "PE", 30011, 0.9)
    assert cmd[1] == "serve" and cmd[cmd.index("--host") + 1] == "127.0.0.1"
    assert cmd[cmd.index("--max-running-requests") + 1] == "1"
    assert "--disable-flashinfer-autotune" in cmd and "--constrained-json-disable-any-whitespace" in cmd
    # December 15, 2026: uncapped caches filled the card and the CUDA graph capture hung with 0 GB free.
    assert cmd[cmd.index("--max-total-tokens") + 1] == "20480"
    # SGLang keeps 5 Mamba slots per request; 4 slots meant zero requests and the server refused to start.
    slots = int(cmd[cmd.index("--max-mamba-cache-size") + 1])
    max_running = int(cmd[cmd.index("--max-running-requests") + 1])
    assert slots // pe.MAMBA_SLOTS_PER_REQUEST >= max_running
    assert int(cmd[cmd.index("--context-length") + 1]) <= pe.MAX_TOTAL_TOKENS


class FakeProc:
    def __init__(self, exit_code=None):
        self.pid, self.returncode, self._exit = 4242, None, exit_code

    def poll(self):
        if self._exit is not None:
            self.returncode = self._exit
        return self.returncode


def _fake_server(monkeypatch, answer, *, health_after=0):
    calls = {"health": 0, "stopped": 0, "popen": None}

    def fake_http(url, body, timeout):
        if url.endswith("/health"):
            calls["health"] += 1
            if calls["health"] <= health_after:
                raise OSError("not up yet")
            return 200, None
        calls["request"] = body
        return 200, answer

    def fake_popen(cmd, **kw):
        calls["popen"] = (cmd, kw)
        return FakeProc()

    monkeypatch.setattr(pe, "_http_json", fake_http)
    monkeypatch.setattr(pe, "_port_in_use", lambda port: False)
    monkeypatch.setattr(pe, "memory_shortfall", lambda settings=None: None)
    monkeypatch.setattr(pe.time, "sleep", lambda s: None)
    monkeypatch.setattr(pe, "stop_server", lambda proc, grace_s=60.0: calls.__setitem__("stopped", calls["stopped"] + 1))
    return calls, fake_popen


def test_expansion_starts_waits_asks_and_always_stops(tmp_path, monkeypatch):
    _pe_folder(tmp_path)
    s = _settings(tmp_path)
    calls, popen = _fake_server(monkeypatch, _answer(), health_after=2)
    stages = []
    result = pe.expand_prompt("a harbour", seed=7, settings=s, log_path=tmp_path / "pe.log", on_stage=stages.append,
                              popen=popen)
    assert result.caption.startswith("A wide harbour") and result.aspect_ratio == "16:9"
    assert result.usage == {"prompt_tokens": 3559, "completion_tokens": 1014}
    assert set(result.timing_s) == {"server_start", "request", "stop", "total"}
    assert calls["stopped"] == 1 and calls["request"]["seed"] == 7
    cmd, kw = calls["popen"]
    assert kw["start_new_session"] is True and kw["preexec_fn"] is pe._die_with_parent
    assert kw["env"]["CUDA_HOME"] == s.H3_IMAGE_PE_CUDA_HOME
    assert kw["env"]["PATH"].startswith(f"{s.H3_IMAGE_PE_CUDA_HOME}/bin")
    assert stages == ["starting the prompt expander", "expanding the prompt"]

    calls, popen = _fake_server(monkeypatch, _answer(finish="length"))
    with pytest.raises(pe.PromptExpansionFailed):
        pe.expand_prompt("a harbour", settings=s, log_path=tmp_path / "pe.log", popen=popen)
    assert calls["stopped"] == 1  # stopped on a bad answer too


def test_a_cancelled_job_stops_the_server_while_it_starts(tmp_path, monkeypatch):
    _pe_folder(tmp_path)
    calls, popen = _fake_server(monkeypatch, _answer(), health_after=10**6)
    with pytest.raises(pe.PromptExpansionFailed, match="cancelled"):
        pe.expand_prompt("a harbour", settings=_settings(tmp_path), log_path=tmp_path / "pe.log", popen=popen,
                         should_stop=lambda: True)
    assert calls["stopped"] == 1


def test_a_server_that_dies_while_starting_reports_its_log(tmp_path, monkeypatch):
    _pe_folder(tmp_path)
    calls, _ = _fake_server(monkeypatch, _answer(), health_after=10**6)
    log = tmp_path / "pe.log"
    log.write_text("RuntimeError: out of memory\n")
    with pytest.raises(pe.PromptExpansionFailed, match="out of memory"):
        pe.expand_prompt("a harbour", settings=_settings(tmp_path), log_path=log, popen=lambda c, **k: FakeProc(1))


# --- the image job ----------------------------------------------------------------------------------------------

class _Store:
    def __init__(self, keyframe=None, job=None):
        self.objs = {"Keyframe": keyframe, "Job": job}
        self.commits = 0

    @contextmanager
    def session(self):
        store = self

        class S:
            def get(self, cls, _id):
                return store.objs.get(cls.__name__)

            def commit(self):
                store.commits += 1
        yield S()


class _Reporter:
    def __init__(self):
        self.stages = []

    def stage_update(self, stage, **kw):
        self.stages.append(stage)


class _Pipeline:
    unloaded = 0

    def unload(self):
        _Pipeline.unloaded += 1


def _run(monkeypatch, params, keyframe=None, expansion=None, error=None, status="running"):
    from backend.tasks import generation_tasks as gt

    store = _Store(keyframe, SimpleNamespace(route_trace={"model": "minimax_h3_image"}, status=status))
    monkeypatch.setattr(gt, "_sync_session", store.session)
    asked = []

    def fake_expand(prompt, **kw):
        asked.append(prompt)
        if error:
            raise error
        return expansion

    monkeypatch.setattr(pe, "expand_prompt", fake_expand)
    gt._expand_h3_image_prompt("job-1", params, _Reporter(), _Pipeline())
    return asked, store


def test_the_job_renders_the_expansion_and_records_both(monkeypatch):
    kf = SimpleNamespace(params={"steps": 6})
    params = {"positive_prompt": "a harbour", "seed": 1213, "source_entity_type": "keyframe",
              "source_entity_id": "kf-1", "route_trace": {"model": "minimax_h3_image"}}
    exp = pe.Expansion(caption="A long harbour description.", aspect_ratio="16:9", timing_s={"total": 80.0})
    asked, store = _run(monkeypatch, params, kf, exp)
    assert asked == ["a harbour"]
    assert params["positive_prompt"] == "A long harbour description."
    assert params["prompt_expansion"]["original"] == "a harbour" and params["prompt_expansion"]["status"] == "expanded"
    assert params["route_trace"]["prompt_expansion"]["expanded"] == "A long harbour description."
    assert kf.params["steps"] == 6 and kf.params["prompt_expansion"]["expanded"] == "A long harbour description."
    assert store.objs["Job"].route_trace["prompt_expansion"]["status"] == "expanded"


def test_the_same_words_reuse_the_saved_expansion(monkeypatch):
    kf = SimpleNamespace(params={"prompt_expansion": {"original": "a harbour", "expanded": "Saved long text."}})
    params = {"positive_prompt": "a harbour", "keyframe_id": "kf-1"}
    asked, _ = _run(monkeypatch, params, kf)
    assert asked == [] and params["positive_prompt"] == "Saved long text."
    assert params["prompt_expansion"]["status"] == "reused"


def test_an_adopted_expansion_renders_as_written(monkeypatch):
    kf = SimpleNamespace(params={"prompt_expansion": {"original": "a harbour", "expanded": "Saved long text."}})
    params = {"positive_prompt": "Saved long text.", "keyframe_id": "kf-1"}
    asked, _ = _run(monkeypatch, params, kf)
    assert asked == [] and params["positive_prompt"] == "Saved long text."
    assert params["prompt_expansion"]["status"] == "already_expanded"


def test_a_missing_expander_renders_the_users_words_with_a_warning(monkeypatch):
    params = {"positive_prompt": "a harbour", "keyframe_id": "kf-1"}
    kf = SimpleNamespace(params={})
    _run(monkeypatch, params, kf, error=pe.PromptExpansionUnavailable("no weights"))
    assert params["positive_prompt"] == "a harbour"
    assert params["prompt_expansion"]["status"] == "unavailable"
    assert "prompt_expansion_unavailable" in params["route_trace"]["warnings"]
    assert "prompt_expansion" not in kf.params  # nothing saved to reuse
    assert kf.params["prompt_expansion_error"]["reason"] == "no weights"  # shown in the storyboard


def test_a_full_card_is_reported_before_the_server_starts(tmp_path, monkeypatch):
    """With 11.8 GB held by other programs (December 15, 2026) the expander, measured at 22.7 GB, cannot fit."""
    s = _settings(tmp_path, H3_IMAGE_PE_MIN_FREE_GB=23.2)
    assert pe.memory_shortfall(s, probe=lambda: (24.0, 31.8)) is None
    assert pe.memory_shortfall(s, probe=lambda: None) is None   # unknown: let the server try
    msg = pe.memory_shortfall(s, probe=lambda: (20.0, 31.8))
    assert "23.2 GB" in msg and "20.0 GB" in msg and "11.8 GB" in msg
    _pe_folder(tmp_path)
    monkeypatch.setattr(pe, "gpu_free_gb", lambda: (20.0, 31.8))
    monkeypatch.setattr(pe, "memory_shortfall", lambda settings=None, probe=None: msg)
    started = []
    with pytest.raises(pe.PromptExpansionFailed, match="free GPU memory"):
        pe.expand_prompt("a harbour", settings=s, popen=lambda *a, **k: started.append(1))
    assert started == []


def test_only_h3_image_text_to_image_is_expanded(monkeypatch):
    from backend.pipelines import image
    from backend.tasks import generation_tasks as gt

    monkeypatch.setattr(gt.SETTINGS, "H3_IMAGE_PE_ENABLED", True)
    monkeypatch.setattr(image, "model_family", lambda path: "h3_image" if path == "/h3i" else "zimage")
    assert gt._wants_prompt_expansion({"model_path": "/h3i", "positive_prompt": "x"})
    assert not gt._wants_prompt_expansion({"model_path": "/zi", "positive_prompt": "x"})
    assert not gt._wants_prompt_expansion({"model_path": "/h3i", "positive_prompt": "x", "mode": "inpaint"})
    assert not gt._wants_prompt_expansion({"model_path": "/h3i", "positive_prompt": "x", "expand_prompt": False})
    assert not gt._wants_prompt_expansion({"model_path": "/h3i", "positive_prompt": "  "})
    monkeypatch.setattr(gt.SETTINGS, "H3_IMAGE_PE_ENABLED", False)
    assert not gt._wants_prompt_expansion({"model_path": "/h3i", "positive_prompt": "x"})


def test_a_job_cancelled_during_expansion_renders_nothing(monkeypatch):
    """December 15, 2026: a job cancelled while the expander started went on to render the one-line prompt."""
    from backend.tasks import generation_tasks as gt

    params = {"positive_prompt": "a harbour", "keyframe_id": "kf-1"}
    with pytest.raises(gt.JobCancelledDuringExpansion):
        _run(monkeypatch, params, SimpleNamespace(params={}), status="cancelled",
             error=pe.PromptExpansionFailed("the job was cancelled while the expander started"))


def test_build_jobs_follow_available_memory(tmp_path, monkeypatch):
    """December 16, 2026: an uncapped first-start kernel build ran 16 compilers and filled 50 GB of RAM and 47 GB of swap."""
    monkeypatch.setattr(pe.os, "cpu_count", lambda: 24)
    mem = tmp_path / "meminfo"
    mem.write_text("MemTotal:       53455872 kB\nMemAvailable:   51380224 kB\n", encoding="ascii")
    assert pe.build_jobs(SimpleNamespace(), str(mem)) == 6          # 49 GB free, 8 GB a job
    mem.write_text("MemAvailable:   2097152 kB\n", encoding="ascii")
    assert pe.build_jobs(SimpleNamespace(), str(mem)) == 1          # never zero
    assert pe.build_jobs(SimpleNamespace(H3_IMAGE_PE_BUILD_JOBS=3), str(mem)) == 3
    assert pe.build_jobs(SimpleNamespace(), str(tmp_path / "missing")) == 4
