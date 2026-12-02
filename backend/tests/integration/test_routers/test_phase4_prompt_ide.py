"""Phase 4 Note v1.0 N1 to N4: Prompt IDE, RefMods gate, scene-plan expansion, LoRA slots and checks."""
import httpx
import pytest
import respx

from backend.models.lora_registry import LoRARegistry
from backend.tests.integration.test_routers.test_phase3_operations import (
    _asset, _clip, _err, _png, _run_last, _setup, fake_runtime, refs_passthrough,  # noqa: F401
)
from backend.tests.unit.test_services.test_h3_prompt import GOOD


@pytest.mark.asyncio
async def test_structured_prompt_commit_and_render(client, db_session, test_engine, h3_profile, tmp_path,
                                                   monkeypatch, dispatched, refs_passthrough):  # noqa: F811
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    clip = await _clip(client, env, core_operation="generate_shot", positive_prompt="flat prompt")
    url = f"/api/projects/{env.pid}/videoclips/{clip['id']}"

    resp = await client.patch(url, json={"structured_prompt_json": {**GOOD, "detailed_description": "[Shot 2] x"}})
    assert resp.status_code == 422 and _err(resp) == "prompt_invalid"
    assert any("expected [Shot 1]" in p for p in resp.json()["detail"]["detail"]["problems"])

    # The draft is stored without validation; commit validates it
    bad_draft = {**GOOD, "detailed_description": "[Shot 1] a [Shot 3] b"}
    assert (await client.patch(url, json={"structured_prompt_draft_json": bad_draft})).status_code == 200
    resp = await client.post(f"{url}/structured-prompt/commit")
    assert resp.status_code == 422 and _err(resp) == "prompt_invalid"
    await client.patch(url, json={"structured_prompt_draft_json": GOOD})
    committed = (await client.post(f"{url}/structured-prompt/commit")).json()
    assert committed["structured_prompt_json"]["summary"] == GOOD["summary"]

    # The worker sends the rendered structured prompt, not positive_prompt (N8)
    log: list = []
    await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                          "source_entity_type": "videoclip", "source_entity_id": clip["id"]})
    assert (await _run_last(test_engine, dispatched, log))["status"] == "done"
    assert log[-1]["prompt"].startswith("Subject definitions: <Subject 1>:") and "flat prompt" not in log[-1]["prompt"]


@pytest.mark.asyncio
async def test_refmods_gate_and_slots(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch, dispatched,
                                      refs_passthrough):  # noqa: F811
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    pic = await _asset(db_session, env.pid, _png(tmp_path / "p.png"))
    clip = await _clip(client, env, core_operation="keep_consistent", positive_prompt="the keeper",
                       refmods_json=[{"slot": "Picture 1", "asset_id": pic, "weight": 0.6}])
    job = {"project_id": env.pid, "type": "video_generation", "source_entity_type": "videoclip",
           "source_entity_id": clip["id"]}
    resp = await client.post("/api/jobs/", json=job)
    assert resp.status_code == 409 and _err(resp) == "capability_unavailable"  # N2-02

    await client.patch(f"/api/projects/{env.pid}/videoclips/{clip['id']}",
                       json={"refmods_json": [{"slot": "Picture 1", "asset_id": pic, "weight": 1.0}]})
    assert (await client.post("/api/jobs/", json=job)).status_code == 201
    log: list = []
    await _run_last(test_engine, dispatched, log)
    assert [k for k, _ in log[-1]["refs"]] == ["image"] and log[-1]["refs"][0][1].endswith("p.png")

    resp = await client.patch(f"/api/projects/{env.pid}/videoclips/{clip['id']}",
                              json={"refmods_json": [{"slot": "Video 1", "asset_id": pic}]})
    assert resp.status_code == 422 and _err(resp) == "prompt_invalid"


@pytest.mark.asyncio
async def test_expand_scene_plan(client, db_session, h3_profile, tmp_path, monkeypatch):
    from backend.config import get_settings

    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    body = {"project_id": env.pid, "brief": "A knight enters a forest at dawn.", "shot_count": 2}
    resp = await client.post("/api/prompts/expand-scene-plan", json=body)
    assert resp.status_code == 503 and _err(resp) == "llm_unavailable"

    monkeypatch.setattr(get_settings(), "LLM_BASE_URL", "http://llm.test/v1")
    reply = {**GOOD, "subject_definitions": [{"tag": "x", "text": "A knight"}]}
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("http://llm.test/v1/chat/completions").mock(side_effect=[
            httpx.Response(200, json={"choices": [{"message": {"content": "Sure! Here it is."}}]}),
            httpx.Response(200, json={"choices": [{"message": {"content": "```json\n" + __import__("json").dumps(
                reply) + "\n```"}}]}),
        ])
        resp = await client.post("/api/prompts/expand-scene-plan",
                                 json={**body, "structured_prompt": {**GOOD, "summary": "old"}})
    assert resp.status_code == 200, resp.text
    out = resp.json()
    assert route.call_count == 2  # one retry after output that is not the schema (N3-03)
    assert out["proposal"]["subject_definitions"] == [{"tag": "Subject 1", "text": "A knight"}]
    assert out["problems"] == [] and {d["field"] for d in out["diff"]} == {"summary", "subject_definitions"}

    with respx.mock() as mock:
        mock.post("http://llm.test/v1/chat/completions").mock(
            return_value=httpx.Response(200, json={"choices": [{"message": {"content": "no json"}}]}))
        resp = await client.post("/api/prompts/expand-scene-plan", json=body)
    assert resp.status_code == 502 and _err(resp) == "llm_bad_output"


@pytest.mark.asyncio
async def test_lora_slots_and_checks(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch, dispatched,
                                     refs_passthrough):  # noqa: F811
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    files = []
    for i in range(5):
        f = tmp_path / f"l{i}.safetensors"
        f.write_bytes(b"x")
        files.append(f)
    loras = [LoRARegistry(name=f"l{i}", display_name=f"L{i}", architecture="minimax_h3", storage_path=str(files[i]),
                          added_by=env.admin.id, core_video_model="minimax_h3",
                          target_partition="ref2va" if i == 0 else "both",
                          lora_compatibility_notes="Hits about twice as hard on Eros Max" if i == 1 else None,
                          recommended_weight=0.5 if i == 1 else None) for i in range(5)]
    db_session.add_all(loras)
    await db_session.commit()
    stage = [{"lora_id": l.id, "weight": 0.8} for l in loras[:4]]
    resp = await client.post(f"/api/projects/{env.pid}/videoclips/", json={
        "track_id": env.track_id, "start_ms": 0, "end_ms": 5167, "frames": 124, "core_operation": "generate_shot",
        "lora_stack": stage})
    assert resp.status_code == 422 and _err(resp) == "profile_limit_violation"

    # three stage12 plus one upscale and one vocal: accepted (N4-02)
    stack = stage[:3] + [{"lora_id": loras[3].id, "weight": 0.5, "slot": "upscale"},
                         {"lora_id": loras[4].id, "weight": 0.5, "slot": "vocal"}]
    clip = await _clip(client, env, core_operation="generate_shot", positive_prompt="x", lora_stack=stack)
    warnings = (await client.get(f"/api/projects/{env.pid}/videoclips/{clip['id']}/lora-check")).json()["warnings"]
    codes = {(w["code"], w.get("lora_id")) for w in warnings}
    assert ("lora_partition_mismatch", loras[0].id) in codes            # ref2va LoRA on a Generate shot
    assert ("lora_compatibility_note", loras[1].id) in codes
    assert ("lora_strength_warning", loras[1].id) in codes              # 0.8 above recommended 0.5
    assert ("lora_slot_unused", loras[3].id) in codes                   # spatial fallback uses no LoRAs
    assert ("lora_strength_warning", None) in codes                     # combined 2.4 above 1.5
    stored = (await client.get(f"/api/projects/{env.pid}/videoclips/{clip['id']}")).json()["lora_stack"]
    assert [e["weight"] for e in stored] == [0.8, 0.8, 0.8, 0.5, 0.5]  # weights never changed (LORA-05)

    # The render applies only the stage12 LoRAs
    applied: list = []

    def runtime(log):
        base = fake_runtime(log)

        class R(base):
            def set_loras(self, loras_):
                applied.extend(loras_)
                return {}
        return R
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from backend.tasks.h3_tasks import execute_job
    await client.post("/api/jobs/", json={"project_id": env.pid, "type": "video_generation",
                                          "source_entity_type": "videoclip", "source_entity_id": clip["id"]})
    with Session(create_engine(str(test_engine.url).replace("+aiosqlite", ""))) as s:
        assert execute_job(s, *dispatched[-1]["args"], runtime_factory=runtime([]))["status"] == "done"
    assert sorted(p for p, _ in applied) == sorted(str(f) for f in files[:3])
