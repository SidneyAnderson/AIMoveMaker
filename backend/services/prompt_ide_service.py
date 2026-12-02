"""H3 Prompt IDE: draft commit and scene-plan expansion (Phase 4 Note v1.0, N1-02 and N3).

expand_scene_plan() calls an OpenAI-compatible chat endpoint (a local llama-server works) and returns a proposal in
the structured prompt schema, its validation problems and a per-field diff. Nothing is saved; the client puts the
proposal into the draft buffer. The API key (Admin secret LLM_API_KEY) is never logged or returned.
"""
import json
import re

import httpx
from fastapi import status
from loguru import logger

from backend.api_errors import raise_api_error
from backend.config import get_settings
from backend.h3_prompt import SECTIONS, validate_structured_prompt

FIELDS = ("subject_definitions", *[k for k, *_ in SECTIONS])

SYSTEM_PROMPT = """You write shot prompts for MiniMax H3, a model that generates video with synchronized audio.
Reply with one JSON object and nothing else, with exactly these keys:
- "version": 1
- "subject_definitions": a list of {"tag": "Subject 1", "text": "..."} with tags numbered from 1 (at most 9)
- "summary": one or two sentences (at most 600 characters)
- "retention_analysis": what must stay consistent across the shot (at most 1200 characters)
- "detailed_description": the shot, using [Shot 1], [Shot 2], ... in order for cuts and <d>[Language: line] for
  spoken dialogue (at most 4000 characters)
- "overall_soundscape": the diegetic sound (at most 800 characters)
- "non_diegetic_music": music that is not in the scene, or "" (at most 400 characters)
Refer to subjects as <Subject 1>, <Subject 2>, ... matching subject_definitions."""


async def commit_draft(row, reference_count: int) -> None:
    """N1-02: validate the draft and copy it over the committed buffer. 422 prompt_invalid when it fails."""
    draft = row.structured_prompt_draft_json
    if not draft:
        raise_api_error(422, "prompt_invalid", "There is no draft structured prompt to commit.",
                        {"problems": ["The draft buffer is empty."]})
    problems = validate_structured_prompt(draft, row.refmods_json, reference_count)
    if problems:
        raise_api_error(422, "prompt_invalid", "The draft structured prompt is not valid.", {"problems": problems})
    row.structured_prompt_json = dict(draft)


def _extract_json(text: str) -> dict | None:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        value = json.loads(text[start:end + 1])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _normalise(proposal: dict) -> dict:
    out = {"version": 1, "subject_definitions": []}
    for i, s in enumerate(proposal.get("subject_definitions") or [], start=1):
        text = s.get("text") if isinstance(s, dict) else s
        if text:
            out["subject_definitions"].append({"tag": f"Subject {i}", "text": str(text).strip()})
    for key, *_ in SECTIONS:
        value = proposal.get(key)
        out[key] = value.strip() if isinstance(value, str) else ""
    return out


def diff(current: dict | None, proposal: dict) -> list[dict]:
    current = current or {}
    return [{"field": f, "before": current.get(f), "after": proposal.get(f)}
            for f in FIELDS if (current.get(f) or None) != (proposal.get(f) or None)]


async def expand_scene_plan(brief: str, structured_prompt: dict | None, shot_count: int | None,
                            user_id: str | None = None, client: httpx.AsyncClient | None = None) -> dict:
    from backend import secrets_store

    s = get_settings()
    if not s.LLM_BASE_URL:
        raise_api_error(status.HTTP_503_SERVICE_UNAVAILABLE, "llm_unavailable",
                        "No scene-plan model is configured (LLM_BASE_URL).")
    key, _ = secrets_store.resolve("LLM_API_KEY", user_id)
    user = f"Brief: {brief.strip()}"
    if shot_count:
        user += f"\nUse exactly {shot_count} shots ([Shot 1] to [Shot {shot_count}])."
    if structured_prompt:
        user += "\nRevise this current prompt rather than starting over:\n" + json.dumps(structured_prompt)
    body = {"model": s.LLM_MODEL or "default", "temperature": 0.4,
            "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]}
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    url = s.LLM_BASE_URL.rstrip("/") + "/chat/completions"

    own = client is None
    client = client or httpx.AsyncClient(timeout=s.LLM_TIMEOUT_S)
    try:
        proposal = None
        for attempt in range(2):  # N3-03: one retry on output that is not the schema
            try:
                resp = await client.post(url, json=body, headers=headers)
                resp.raise_for_status()
                content = resp.json()["choices"][0]["message"]["content"]
            except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                logger.warning(f"Scene-plan model call failed: {type(exc).__name__}")
                raise_api_error(status.HTTP_503_SERVICE_UNAVAILABLE, "llm_unavailable",
                                "The scene-plan model did not answer.")
            parsed = _extract_json(content)
            if parsed is not None and parsed.get("summary") is not None:
                proposal = _normalise(parsed)
                break
            body["messages"].append({"role": "assistant", "content": content[:2000]})
            body["messages"].append({"role": "user", "content": "Reply with only the JSON object described."})
        if proposal is None:
            raise_api_error(status.HTTP_502_BAD_GATEWAY, "llm_bad_output",
                            "The scene-plan model did not return the structured prompt schema.")
    finally:
        if own:
            await client.aclose()
    return {"proposal": proposal, "problems": validate_structured_prompt(proposal),
            "diff": diff(structured_prompt, proposal)}
