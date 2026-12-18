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
API_V1 = "https://console.vast.ai/api/v1"   # the instance list (Vast retired the v0 list)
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
        # The billed rate includes storage for the rented disk (seen live: $0.621/h listed, $0.724/h billed)
        o = vm.VastOffer("1", "RTX 5090", 32607, 1, "13.0", 0.621, 0.99, storage_cost_per_gb_month=0.63)
        assert abs(o.hourly_with_disk(120) - 0.7246) < 0.001
        assert abs(o.estimate_usd(120, disk_gb=120) - 1.449) < 0.005
        # Hosts with a slow or broken network are filtered out (fifth live run: SSH never opened)
        c.search_offers(30000, limit=3, min_inet_down_mbps=500)
        assert json.loads(search.calls[1].request.content)["inet_down"] == {"gte": 500.0}
        assert "inet_down" not in sent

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


def test_list_instances_reads_every_v1_page():
    """Vast retired GET /api/v0/instances/ (HTTP 410, December 9, 2026). The list comes from /api/v1, 25 a page,
    with next_token passed back as after_token; a list that never ends raises instead of passing as partial."""
    pages = {None: ([{"id": i} for i in range(25)], "tok1"), "tok1": ([{"id": 25}, {"id": 26}], None)}
    seen = []

    def page(request):
        token = request.url.params.get("after_token")
        seen.append((request.url.params.get("limit"), token))
        rows, nxt = pages[token]
        return httpx.Response(200, json={"success": True, "instances": rows, "next_token": nxt,
                                         "instances_found": len(rows), "total_instances": 27})

    with respx.mock(assert_all_called=False) as mock:
        old = mock.get(f"{API}/instances/").mock(return_value=httpx.Response(410, json={"success": False}))
        mock.get(f"{API_V1}/instances/").mock(side_effect=page)
        listed = vm.VastClient("secret-key").list_instances()
        assert [i["id"] for i in listed] == list(range(27)) and not old.called
        assert seen == [("25", None), ("25", "tok1")]

        mock.get(f"{API_V1}/instances/").mock(return_value=httpx.Response(200, json={
            "instances": [{"id": 1}], "next_token": "again"}))
        with pytest.raises(vm.VastError) as exc:
            vm.VastClient("secret-key").list_instances()
        assert exc.value.error_code == "vastai_unavailable"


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
        if "pip install" in command or "import backend.remote_run" in command:
            return subprocess.CompletedProcess(args, 0, "", "")
        if "hf download" in command:
            Path(command.split("--local-dir ")[1].split(" ")[0]).mkdir(parents=True, exist_ok=True)
            return subprocess.CompletedProcess(args, 0, "", "")
        if command.startswith("mkdir -p"):
            Path(command.split(" ", 2)[2].strip("'")).mkdir(parents=True, exist_ok=True)
            return subprocess.CompletedProcess(args, 0, "", "")
        if "aimm_ready" in command or command == "true":   # onstart wait; SSH readiness probe
            return subprocess.CompletedProcess(args, 0, "", "")
        if "backend.remote_run" in command:
            if self.fail_remote:
                return subprocess.CompletedProcess(args, 1, "", "CUDA error: out of memory")
            from backend.remote_run import run_payload

            payload = json.loads(Path(command.split()[-1]).read_text())
            lines = []
            from backend.remote_run import to_line   # the real serializer, as on the instance

            run_payload(payload, emit=lambda e: lines.append(to_line(e)),
                        runtime_factory=fake_runtime(self.log))
            return subprocess.CompletedProcess(args, 0, "\n".join(lines), "")
        raise AssertionError(f"unexpected command {args}")


def _mock_vast(mock, dph=0.62):
    mock.put(f"{API}/asks/11/").mock(return_value=httpx.Response(200, json={"success": True, "new_contract": 901}))
    mock.get(f"{API}/instances/901/").mock(return_value=httpx.Response(200, json={"instances": {
        "actual_status": "running", "ssh_host": "ssh9.vast.ai", "ssh_port": 4022, "dph_total": dph,
        "gpu_name": "RTX 5090", "num_gpus": 1}}))
    mock.post(f"{API}/instances/901/ssh", name="attach").mock(
        return_value=httpx.Response(200, json={"success": True}))
    mock.get(f"{API}/ssh/").mock(return_value=httpx.Response(200, json={"ssh_keys": []}))
    mock.get(f"{API_V1}/instances/").mock(return_value=httpx.Response(200, json={"instances": []}))  # gone after destroy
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
        attached = mock["attach"].called
    assert out == {"status": "done", "instance_id": "901"} and delete.called
    # The account key is enough; the per-instance attach is a fallback only (sixth live run: it left the host's
    # authorized_keys file in a state the SSH server refused).
    assert attached is False
    # Only what the route needs travels: the code, one generator checkpoint and the text encoder; the H3 VAEs and
    # configs come from Hugging Face on the instance, without the bf16 transformer and text-encoder weights.
    pushed = [a[-2] for a in inst.rsync_args if "@" not in a[-2]]
    ckpts = [p for p in pushed if p.endswith("modelopt_nvfp4.pth")]
    assert len(ckpts) == 2 and any("transformer-modelopt-nvfp4-turbo8" in p for p in ckpts)  # default base
    assert not any("MiniMax-H3" in p and not p.endswith(".pth") for p in pushed)
    hf = next(c for c in inst.commands if "hf download" in c)
    assert hf.startswith("export PATH=/venv/main/bin:$PATH && ")  # non-interactive SSH needs the image's PATH
    assert "MiniMaxAI/MiniMax-H3" in hf
    # One --exclude per pattern: after a single flag the CLI reads further values as files to download and ignores
    # the exclude, which fetched the 125 GB of bf16 weights on the third live run.
    from backend.tasks.vastai_tasks import H3_MODEL_EXCLUDES, H3_MODEL_INCLUDES
    for pattern in H3_MODEL_EXCLUDES:
        assert f"--exclude '{pattern}'" in hf
    assert hf.count("--exclude") == len(H3_MODEL_EXCLUDES) >= 3
    # An allow-list as well: the repository also holds FL2VA/ and Ref2VA/ folders (144 GB each) that a deny-list
    # alone let through on the eighth live run. Only top-level Diffusers pieces are named, never a bare wildcard.
    for pattern in H3_MODEL_INCLUDES:
        assert f"--include '{pattern}'" in hf
    assert hf.count("--include") == len(H3_MODEL_INCLUDES) and "'vae/*'" in hf
    assert not any(p.startswith("*") or p.startswith(("FL2VA", "Ref2VA")) for p in H3_MODEL_INCLUDES)
    assert any("pip install" in c and "requirements/h3.txt" in c for c in inst.commands)
    order = [next(i for i, c in enumerate(inst.commands) if key in c)
             for key in ("pip install", "import backend.remote_run", "hf download", "-m backend.remote_run")]
    assert order == sorted(order)   # the import check runs before any large transfer
    first_big = next(i for i, a in enumerate(inst.calls) if a[0] == "rsync" and a[-2].endswith(".pth"))
    check = next(i for i, a in enumerate(inst.calls) if a[0] == "ssh" and "import backend.remote_run" in a[-1])
    assert check < first_big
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

    # SSH refuses the account key: the per-instance attach is the second chance, and the job goes on from there
    class RefusesUntilAttached(FakeInstance):
        unlocked = False

        def __call__(self, args):
            if args[0] == "ssh" and args[-1] == "true" and not self.unlocked:
                return subprocess.CompletedProcess(args, 255, "", "root@host: Permission denied (publickey).")
            return super().__call__(args)

    job3 = Job(user_id=env.engineer.id, project_id=env.pid, type="video_generation", source_entity_type="videoclip",
               source_entity_id=clip["id"], gpu_target="vastai", user_ack=True)
    db_session.add(job3)
    await db_session.commit()
    monkeypatch.setattr(get_settings(), "VASTAI_SSH_WAIT_S", -1)   # one round per wait
    locked = RefusesUntilAttached([], fail_remote=True)
    with respx.mock(assert_all_called=False) as mock:
        delete = _mock_vast(mock)

        def attach(request):
            locked.unlocked = True
            return httpx.Response(200, json={"success": True})
        mock["attach"].mock(side_effect=attach)
        with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
            out = execute_vast_job(s, job3.id, "minimax_h3", "generate_shot", request, "11",
                                   client=vm.VastClient("vast-key"), run=locked, sleep=lambda _: None)
    assert out["error_code"] == "vastai_remote_failed" and delete.called   # got past SSH, to the remote job itself
    await db_session.refresh(job3)
    assert job3.route_trace["vastai"]["instance_key_attach"] == "used (second chance)"

    # Still refused after the second chance: the job fails as an unusable host and the instance is destroyed
    job4 = Job(user_id=env.engineer.id, project_id=env.pid, type="video_generation", source_entity_type="videoclip",
               source_entity_id=clip["id"], gpu_target="vastai", user_ack=True)
    db_session.add(job4)
    await db_session.commit()
    with respx.mock(assert_all_called=False) as mock:
        delete = _mock_vast(mock)
        with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
            out = execute_vast_job(s, job4.id, "minimax_h3", "generate_shot", request, "11",
                                   client=vm.VastClient("vast-key"), run=RefusesUntilAttached([]),
                                   sleep=lambda _: None)
    assert out == {"status": "failed", "error_code": "vastai_instance_failed"} and delete.called

    # The instance never starts (ninth live run: 40 minutes pulling the image): it is destroyed, and the cost is
    # the disk storage that was billed meanwhile, not zero
    job5 = Job(user_id=env.engineer.id, project_id=env.pid, type="video_generation", source_entity_type="videoclip",
               source_entity_id=clip["id"], gpu_target="vastai", user_ack=True)
    db_session.add(job5)
    await db_session.commit()
    monkeypatch.setattr(get_settings(), "VASTAI_START_TIMEOUT_S", -1)
    never = FakeInstance([])
    with respx.mock(assert_all_called=False) as mock:
        delete = _mock_vast(mock)
        mock.get(f"{API}/instances/901/").mock(return_value=httpx.Response(200, json={"instances": {
            "actual_status": "loading", "storage_total_cost": 0.0222, "dph_total": 0.62}}))
        with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
            out = execute_vast_job(s, job5.id, "minimax_h3", "generate_shot", request, "11",
                                   client=vm.VastClient("vast-key"), run=never, sleep=lambda _: None)
    assert out == {"status": "failed", "error_code": "vastai_instance_failed"} and delete.called and never.calls == []
    await db_session.refresh(job5)
    assert job5.route_trace["vastai"]["billed"] == "storage only (the instance never started)"
    assert job5.cost_actual_usd is not None and job5.cost_actual_usd < 0.01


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


def test_wait_for_ssh_retries_until_the_server_answers():
    """A running instance may refuse SSH for a while (fourth live run): retry on ssh's own exit code 255, on the
    direct address first and then through the proxy."""
    answers = [255, 255, 0]
    probes, naps = [], []

    def run(args):
        probes.append(args)
        return subprocess.CompletedProcess(args, answers.pop(0), "", "ssh: connect to host x port 1: Connection refused")
    target = vm.SshTarget(host="203.0.113.7", port=41022, key_path="/k")
    assert vm.wait_for_ssh(target, run, sleep=naps.append) == (target, 3) and len(naps) == 2
    assert probes[0][-2:] == ["root@203.0.113.7", "true"] and "ConnectTimeout=10" in probes[0]
    with pytest.raises(vm.VastError) as exc:
        vm.wait_for_ssh(target, lambda a: subprocess.CompletedProcess(a, 255, "", "Connection refused"),
                        timeout_s=-1, sleep=naps.append)
    assert exc.value.error_code == "vastai_instance_failed" and "Connection refused" in exc.value.message
    assert "Pick another offer" in exc.value.message

    # Direct refuses, the proxy answers: the proxy target is the one the job uses
    both = vm.ssh_targets({"public_ipaddr": "203.0.113.7", "ports": {"22/tcp": [{"HostPort": "41022"}]},
                           "ssh_host": "ssh5.vast.ai", "ssh_port": 2200}, "/k")
    assert [t.host for t in both] == ["203.0.113.7", "ssh5.vast.ai"]
    assert len(vm.ssh_targets({"ssh_host": "ssh5.vast.ai", "ssh_port": 2200}, "/k")) == 1

    def proxy_only(args):
        return subprocess.CompletedProcess(args, 0 if "root@ssh5.vast.ai" in args else 255, "", "Connection refused")
    chosen, rounds = vm.wait_for_ssh(both, proxy_only, sleep=naps.append)
    assert (chosen.host, chosen.port, rounds) == ("ssh5.vast.ai", 2200, 1)


@pytest.mark.asyncio
async def test_paid_connections_terminate_and_reap(client, db_session, h3_profile, tmp_path, monkeypatch):
    """Owner rule (December 2, 2026): paid connections are visible, can be terminated, and are never left behind."""
    import time

    from backend import secrets_store
    from backend.tests.conftest import act_as

    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    resp = await client.get("/api/integrations/paid-connections")
    assert resp.status_code == 200 and resp.json()["configured"] is False and resp.json()["connections"] == []

    monkeypatch.setattr(secrets_store, "resolve", lambda k, u=None: ("vast-key", "server_env") if k == "VASTAI_API_KEY"
                        else (None, "unset"))
    clip = await _clip(client, env, core_operation="generate_shot", positive_prompt="x")
    running = Job(user_id=env.engineer.id, project_id=env.pid, type="video_generation", gpu_target="vastai",
                  source_entity_type="videoclip", source_entity_id=clip["id"], status="running", user_ack=True,
                  vastai_instance_id="501")
    finished = Job(user_id=env.engineer.id, project_id=env.pid, type="video_generation", gpu_target="vastai",
                   source_entity_type="videoclip", source_entity_id=clip["id"], status="failed", user_ack=True,
                   vastai_instance_id="502")
    db_session.add_all([running, finished])
    await db_session.commit()
    live = [
        {"id": 501, "label": f"aimm-{running.id[:8]}", "actual_status": "running", "gpu_name": "RTX 5090",
         "dph_total": 0.6, "start_date": time.time() - 1800, "geolocation": "California, US", "num_gpus": 1},
        {"id": 502, "label": f"aimm-{finished.id[:8]}", "actual_status": "running", "dph_total": 0.5,
         "start_date": time.time() - 600},                                   # ours, its job already failed: orphan
        {"id": 503, "label": "aimm-deadbeef", "actual_status": "exited", "dph_total": 0.5},   # ours, no job: orphan
        {"id": 777, "label": "sid-own-experiment", "actual_status": "running", "dph_total": 1.0},  # not ours
    ]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{API_V1}/instances/").mock(side_effect=lambda r: httpx.Response(200, json={"instances": list(live)}))

        def destroy(request):
            iid = int(request.url.path.rstrip("/").split("/")[-1])
            live[:] = [i for i in live if i["id"] != iid]
            return httpx.Response(200, json={"success": True})
        deleted = mock.delete(url__regex=rf"{API}/instances/\d+/").mock(side_effect=destroy)

        seen = (await client.get("/api/integrations/paid-connections")).json()
        assert seen["configured"] is True and "Only destroying the instance stops" in seen["billing_note"]
        first = next(c for c in seen["connections"] if c["instance_id"] == "501")
        assert first["managed_by_app"] and first["job_id"] == running.id and first["billing_gpu"] is True
        assert 29 <= first["minutes"] <= 31 and 0.29 <= first["estimated_cost_usd"] <= 0.31
        assert next(c for c in seen["connections"] if c["instance_id"] == "777")["managed_by_app"] is False

        # Reap (Admin only): our orphans go, the running job's instance and the user's own instance stay
        assert (await client.post("/api/integrations/vastai/reap")).status_code == 403
        act_as(env.admin)
        reaped = (await client.post("/api/integrations/vastai/reap")).json()
        assert sorted(d["instance_id"] for d in reaped["destroyed"]) == ["502", "503"]
        assert all(d["verified_gone"] for d in reaped["destroyed"])
        assert {k["instance_id"] for k in reaped["kept"]} == {"501", "777"}

        # Terminate: the job's owner or an Admin; the job is cancelled and the instance verified gone
        act_as(env.creative)
        resp = await client.post("/api/integrations/vastai/instances/501/terminate")
        assert resp.status_code == 403 and _err(resp) == "insufficient_role"
        act_as(env.engineer)
        done = (await client.post("/api/integrations/vastai/instances/501/terminate")).json()
        assert done == {"instance_id": "501", "destroyed": True, "job_id": running.id}
        await db_session.refresh(running)
        assert (running.status, running.error_code) == ("cancelled", "vastai_terminated")
        assert [i["id"] for i in live] == [777] and deleted.call_count == 3


@pytest.mark.asyncio
async def test_cancelling_a_cloud_job_destroys_its_instance(client, db_session, h3_profile, tmp_path, monkeypatch):
    from backend import secrets_store

    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    monkeypatch.setattr(secrets_store, "resolve", lambda k, u=None: ("vast-key", "server_env") if k == "VASTAI_API_KEY"
                        else (None, "unset"))
    clip = await _clip(client, env, core_operation="generate_shot", positive_prompt="x")
    job = Job(user_id=env.engineer.id, project_id=env.pid, type="video_generation", gpu_target="vastai",
              source_entity_type="videoclip", source_entity_id=clip["id"], status="running", user_ack=True,
              vastai_instance_id="909")
    db_session.add(job)
    await db_session.commit()
    live = [{"id": 909, "label": "aimm-x", "actual_status": "running", "dph_total": 0.6}]
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{API_V1}/instances/").mock(side_effect=lambda r: httpx.Response(200, json={"instances": list(live)}))
        delete = mock.delete(f"{API}/instances/909/").mock(side_effect=lambda r: (live.clear(), httpx.Response(
            200, json={"success": True}))[1])
        resp = await client.delete(f"/api/jobs/{job.id}")
    assert resp.status_code == 204 and delete.called and live == []


def test_remote_result_line_survives_decimal_and_datetime():
    """The eleventh live run rendered its shot and lost it: the job row's cost estimate is a Decimal and the result
    line could not be written. Rows are plain JSON values now, and the line writer never raises on a value type."""
    from datetime import datetime, timezone
    from decimal import Decimal

    from backend.remote_run import dict_to_row, row_to_dict, to_line

    job = Job(id="j1", user_id="u", project_id="p", type="video_generation", cost_estimate_usd=Decimal("1.5213"),
              started_at=datetime(2026, 12, 2, tzinfo=timezone.utc))
    row = row_to_dict(job)
    assert row["cost_estimate_usd"] == 1.5213 and isinstance(row["cost_estimate_usd"], float)
    assert row["started_at"] == "2026-12-02T00:00:00+00:00"
    assert json.loads(to_line({"event": "result", "job": row}))["job"]["cost_estimate_usd"] == 1.5213
    assert json.loads(to_line({"n": Decimal("0.25"), "t": datetime(2026, 12, 2), "p": Path("/x")})) == {
        "n": 0.25, "t": "2026-12-02T00:00:00", "p": "/x"}
    # A payload written with default=str carries the estimate as text; it goes back into the Numeric column
    back = dict_to_row(Job, {**row, "cost_estimate_usd": "1.5213"})
    assert back.cost_estimate_usd == Decimal("1.5213")
