"""Phase 5 Vast.ai VM worker (v1 PRD 6.4 / 9.5) against a mocked Vast.ai API and a simulated instance.

No real instance is rented: the API is mocked with respx, and SSH / rsync are simulated by a runner that copies
files into a local folder standing in for the instance and runs `backend.remote_run` in-process with a fake
H3 runtime.
"""
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import respx
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from backend.engines import media
from backend.integrations import vastai_vm as vm
from backend.models.asset import Asset
from backend.models.job import Job
from backend.models.video_clip import VideoClip
from backend.tests.integration.test_routers.test_phase3_operations import _clip, _err, _setup, fake_runtime

API = "https://console.vast.ai/api/v0"
pytestmark = pytest.mark.skipif(not media.available(), reason="ffmpeg not installed")


def test_client_search_create_wait_destroy():
    with respx.mock(assert_all_called=False) as mock:
        search = mock.post(f"{API}/bundles/").mock(return_value=httpx.Response(200, json={"offers": [
            {"id": 11, "gpu_name": "RTX 5090", "gpu_ram": 32607, "num_gpus": 1, "cuda_max_good": 12.8,
             "dph_total": 0.62, "reliability": 0.998},
            {"id": 12, "gpu_name": "H100 SXM", "gpu_ram": 81559, "num_gpus": 1, "cuda_max_good": 12.9,
             "dph_total": 2.1, "reliability": 0.999}]}))
        c = vm.VastClient("secret-key")
        offers = c.search_offers(30000, limit=3)
        sent = json.loads(search.calls[0].request.content)
        assert sent["gpu_ram"] == {"gte": 30000} and sent["order"] == [["dph_total", "asc"]]
        assert search.calls[0].request.headers["Authorization"] == "Bearer secret-key"
        assert [o.offer_id for o in offers] == ["11", "12"] and offers[0].price_per_hr_usd == 0.62

        mock.put(f"{API}/asks/11/").mock(return_value=httpx.Response(405))
        mock.post(f"{API}/asks/11/").mock(return_value=httpx.Response(200, json={"success": True,
                                                                                "new_contract": 777}))
        assert c.create_instance("11", "img", 50) == "777"  # PUT per one docs page, POST per the other
        states = iter([{"actual_status": None}, {"actual_status": "loading"},
                       {"actual_status": "running", "ssh_host": "ssh5.vast.ai", "ssh_port": 2200, "dph_total": 0.62}])
        mock.get(f"{API}/instances/777/").mock(side_effect=lambda r: httpx.Response(200, json={
            "instances": next(states)}))
        slept = []
        assert c.wait_running("777", sleep=slept.append)["ssh_port"] == 2200 and len(slept) == 2
        delete = mock.delete(f"{API}/instances/777/").mock(return_value=httpx.Response(200, json={"success": True}))
        c.destroy("777")
        assert delete.called

        mock.post(f"{API}/bundles/").mock(return_value=httpx.Response(401))
        with pytest.raises(vm.VastError) as exc:
            c.search_offers(1)
        assert exc.value.error_code == "vastai_invalid_key" and "secret-key" not in exc.value.message
    with pytest.raises(vm.VastError) as exc:
        vm.VastClient("")
    assert exc.value.error_code == "vastai_not_configured"


class FakeInstance:
    """SSH and rsync against a local folder that stands in for the instance."""

    def __init__(self, runtime_log: list, fail_remote: bool = False):
        self.log, self.calls, self.fail_remote, self.rsync_args, self.commands = runtime_log, [], fail_remote, [], []

    def __call__(self, args):
        self.calls.append(args)
        if args[0] == "rsync":
            src, dst = args[-2], args[-1]
            self.rsync_args.append(args)
            if src.endswith(("/backend", "/requirements")):
                return subprocess.CompletedProcess(args, 0, "", "")  # code is already importable in-process
            if "@" in src:  # pull: user@host:/remote/path/ -> local dir
                shutil.copytree(src.split(":", 1)[1], dst, dirs_exist_ok=True)
            else:
                remote = Path(dst.split(":", 1)[1])
                remote.mkdir(parents=True, exist_ok=True)
                if Path(src).is_dir():
                    shutil.copytree(src, remote if src.endswith("/") else remote / Path(src).name,
                                    dirs_exist_ok=True)
                else:
                    shutil.copy2(src, remote / Path(src).name)
            return subprocess.CompletedProcess(args, 0, "", "")
        command = args[-1]
        self.commands.append(command)
        if "pip install" in command:
            return subprocess.CompletedProcess(args, 0, "", "")
        if "hf download" in command:
            Path(command.split("--local-dir ")[1].split(" ")[0]).mkdir(parents=True, exist_ok=True)
            return subprocess.CompletedProcess(args, 0, "", "")
        if command.startswith("mkdir -p"):
            Path(command.split(" ", 2)[2].strip("'")).mkdir(parents=True, exist_ok=True)
            return subprocess.CompletedProcess(args, 0, "", "")
        if "aimm_ready" in command:
            return subprocess.CompletedProcess(args, 0, "", "")
        if "backend.remote_run" in command:
            if self.fail_remote:
                return subprocess.CompletedProcess(args, 1, "", "CUDA error: out of memory")
            from backend.remote_run import run_payload

            payload = json.loads(Path(command.split()[-1]).read_text())
            lines = []
            run_payload(payload, emit=lambda e: lines.append(json.dumps(e, default=str)),
                        runtime_factory=fake_runtime(self.log))
            return subprocess.CompletedProcess(args, 0, "\n".join(lines), "")
        raise AssertionError(f"unexpected command {args}")


def _mock_vast(mock, dph=0.62):
    mock.put(f"{API}/asks/11/").mock(return_value=httpx.Response(200, json={"success": True, "new_contract": 901}))
    mock.get(f"{API}/instances/901/").mock(return_value=httpx.Response(200, json={"instances": {
        "actual_status": "running", "ssh_host": "ssh9.vast.ai", "ssh_port": 4022, "dph_total": dph,
        "gpu_name": "RTX 5090", "num_gpus": 1}}))
    mock.post(f"{API}/instances/901/ssh").mock(return_value=httpx.Response(200, json={"success": True}))
    mock.get(f"{API}/ssh/").mock(return_value=httpx.Response(200, json={"ssh_keys": []}))
    mock.post(f"{API}/ssh/").mock(return_value=httpx.Response(200, json={"success": True}))
    return mock.delete(f"{API}/instances/901/").mock(return_value=httpx.Response(200, json={"success": True}))


@pytest.mark.asyncio
async def test_burst_job_end_to_end(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch, dispatched):
    from backend import secrets_store
    from backend.config import get_settings
    from backend.tasks.vastai_tasks import execute_vast_job

    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    clip = await _clip(client, env, core_operation="generate_shot", positive_prompt="a lighthouse")
    job = {"project_id": env.pid, "type": "video_generation", "source_entity_type": "videoclip",
           "source_entity_id": clip["id"], "gpu_target": "vastai"}
    resp = await client.post("/api/jobs/", json=job)
    assert resp.status_code == 422 and _err(resp) == "vastai_ack_required"   # v1 6.4: never without the user's OK
    resp = await client.post("/api/jobs/", json={**job, "user_ack": True, "vastai_offer_id": "11"})
    assert resp.status_code == 409 and _err(resp) == "vastai_not_configured"

    key = tmp_path / "id_ed25519"
    key.write_text("PRIVATE")
    Path(str(key) + ".pub").write_text("ssh-ed25519 AAAA test")
    monkeypatch.setattr(get_settings(), "VASTAI_SSH_KEY_PATH", str(key))
    monkeypatch.setattr(get_settings(), "VASTAI_REMOTE_ROOT", str(tmp_path / "instance" / "workspace" / "aimm"))
    monkeypatch.setattr(secrets_store, "resolve", lambda k, u=None: ("vast-key", "server_env") if k == "VASTAI_API_KEY"
                        else (None, "unset"))
    resp = await client.post("/api/jobs/", json={**job, "user_ack": True, "vastai_offer_id": "11",
                                                 "cost_estimate_usd": 0.16})
    assert resp.status_code == 201, resp.text
    assert resp.json()["gpu_target"] == "vastai" and resp.json()["user_ack"] is True
    sent = dispatched[-1]
    assert (sent["task"], sent["queue"], sent["args"][4]) == ("vastai.run_core_operation", "default", "11")

    log: list = []
    inst = FakeInstance(log)
    with respx.mock(assert_all_called=False) as mock:
        delete = _mock_vast(mock)
        with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
            out = execute_vast_job(s, *sent["args"], client=vm.VastClient("vast-key"), run=inst,
                                   sleep=lambda _: None)
    assert out == {"status": "done", "instance_id": "901"} and delete.called
    # Only what the route needs travels: the code, one generator checkpoint and the text encoder; the H3 VAEs and
    # configs come from Hugging Face on the instance, without the bf16 transformer and text-encoder weights.
    pushed = [a[-2] for a in inst.rsync_args if "@" not in a[-2]]
    ckpts = [p for p in pushed if p.endswith("modelopt_nvfp4.pth")]
    assert len(ckpts) == 2 and any("transformer-modelopt-nvfp4-turbo4" in p for p in ckpts)
    assert not any("MiniMax-H3" in p and not p.endswith(".pth") for p in pushed)
    hf = next(c for c in inst.commands if "hf download" in c)
    assert hf.startswith("export PATH=/opt/conda/bin:$PATH && ")  # non-interactive SSH needs the conda PATH
    assert "MiniMaxAI/MiniMax-H3" in hf and "'transformer/*.safetensors'" in hf and "'text_encoder/*.safetensors'" in hf
    assert any("pip install" in c and "requirements/h3.txt" in c for c in inst.commands)
    assert log and log[-1]["partition"] == "fl2va" and log[-1]["prompt"] == "a lighthouse"
    ssh_calls = [c for c in inst.calls if c[0] == "ssh"]
    assert all("-i" in c and str(key) in c and "BatchMode=yes" in c for c in ssh_calls)
    row = (await db_session.execute(__import__("sqlalchemy").select(Job).where(Job.id == sent["args"][0]))).scalar_one()
    await db_session.refresh(row)
    assert (row.status, row.vastai_instance_id) == ("done", "901") and row.cost_actual_usd is not None
    trace = row.route_trace
    assert trace["tool_id"] == "h3.fl2va.t2va" and trace["vastai"]["destroyed"] is True
    assert trace["vastai"]["account_key_added"] is True  # the key is registered before the instance is created
    assert trace["vastai"]["transfer_up_mb"] >= 0 and "transfer_down_s" in trace["vastai"]
    c = await db_session.get(VideoClip, clip["id"])
    await db_session.refresh(c)
    out_asset = await db_session.get(Asset, c.output_asset_id)
    assert Path(out_asset.storage_path).exists() and "vastai" in out_asset.storage_path
    assert media.probe(out_asset.storage_path).has_audio


@pytest.mark.asyncio
async def test_burst_failure_destroys_instance(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch,
                                               dispatched):
    from backend.config import get_settings
    from backend.tasks.vastai_tasks import execute_vast_job

    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    clip = await _clip(client, env, core_operation="generate_shot", positive_prompt="x")
    key = tmp_path / "k"
    key.write_text("PRIVATE")
    Path(str(key) + ".pub").write_text("ssh-ed25519 AAAA test")
    monkeypatch.setattr(get_settings(), "VASTAI_SSH_KEY_PATH", str(key))
    monkeypatch.setattr(get_settings(), "VASTAI_REMOTE_ROOT", str(tmp_path / "instance"))
    async_job = Job(user_id=env.engineer.id, project_id=env.pid, type="video_generation",
                    source_entity_type="videoclip", source_entity_id=clip["id"], gpu_target="vastai", user_ack=True)
    db_session.add(async_job)
    await db_session.commit()
    request = {"project_id": env.pid, "clip_id": clip["id"], "prompt": "x", "base_variant": "turbo4"}
    with respx.mock(assert_all_called=False) as mock:
        delete = _mock_vast(mock)
        with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
            out = execute_vast_job(s, async_job.id, "minimax_h3", "generate_shot", request, "11",
                                   client=vm.VastClient("vast-key"), run=FakeInstance([], fail_remote=True),
                                   sleep=lambda _: None)
    assert out == {"status": "failed", "error_code": "vastai_remote_failed"} and delete.called  # no retry, destroyed
    await db_session.refresh(async_job)
    assert async_job.status == "failed" and "out of memory" in async_job.error_msg

    # Spend cap: with the budget already used up, no remote step runs and the instance is still destroyed
    job2 = Job(user_id=env.engineer.id, project_id=env.pid, type="video_generation", source_entity_type="videoclip",
               source_entity_id=clip["id"], gpu_target="vastai", user_ack=True)
    db_session.add(job2)
    await db_session.commit()
    inst = FakeInstance([])
    with respx.mock(assert_all_called=False) as mock:
        delete = _mock_vast(mock, dph=0.6)
        with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
            out = execute_vast_job(s, job2.id, "minimax_h3", "generate_shot", request, "11",
                                   client=vm.VastClient("vast-key"), run=inst, sleep=lambda _: None, budget_usd=0.0)
    assert out == {"status": "failed", "error_code": "vastai_budget_exceeded"} and delete.called
    assert inst.calls == []


def test_budget_runner_limits_each_command():
    import time

    seen = {}

    def run(args, timeout=None):
        seen["timeout"] = timeout
        return subprocess.CompletedProcess(args, 0, "", "")
    guarded = vm.budget_runner(run, time.time() - 1800, dph=0.6, budget_usd=1.2)  # 2 h of budget, 30 min used
    guarded(["ssh", "x"])
    assert 5300 < seen["timeout"] <= 5400
    with pytest.raises(vm.VastError) as exc:
        vm.budget_runner(run, time.time() - 7300, dph=0.6, budget_usd=1.2)(["ssh", "x"])
    assert exc.value.error_code == "vastai_budget_exceeded"
    direct = vm.ssh_target({"public_ipaddr": "203.0.113.7", "ports": {"22/tcp": [{"HostPort": "41022"}]},
                            "ssh_host": "ssh5.vast.ai", "ssh_port": 2200}, "/k")
    assert (direct.host, direct.port) == ("203.0.113.7", 41022)
    assert vm.ssh_target({"ssh_host": "ssh5.vast.ai", "ssh_port": 2200}, "/k").host == "ssh5.vast.ai"
