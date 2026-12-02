"""Civitai intake (IMPORT-02/03, A6.6): references, error codes, key only in the Authorization header."""
import httpx
import pytest
import respx

from backend.integrations import civitai

KEY = "test-civitai-key-not-real"


def test_parse_reference():
    r = civitai.parse_reference("https://civitai.com/models/2168120/instapic?modelVersionId=3472429")
    assert (r.model_id, r.version_id) == ("2168120", "3472429")
    r = civitai.parse_reference("https://civitai.com/api/download/models/3421124")
    assert (r.model_id, r.version_id) == (None, "3421124")
    assert civitai.parse_reference(model_id="5").model_id == "5"
    with pytest.raises(civitai.CivitaiError) as exc:
        civitai.parse_reference("https://example.com/x")
    assert exc.value.error_code == "civitai_not_found"


@respx.mock
def test_resolve_and_download(tmp_path):
    respx.get("https://civitai.com/api/v1/model-versions/42").mock(return_value=httpx.Response(200, json={
        "id": 42, "modelId": 7, "name": "v1", "baseModel": "MiniMax H3", "trainedWords": ["foo"],
        "files": [{"name": "my lora.safetensors", "sizeKB": 1, "primary": True, "metadata": {"format": "SafeTensor"}}],
        "model": {"name": "My LoRA", "type": "LORA"}}))
    route = respx.get("https://civitai.com/api/download/models/42").mock(
        return_value=httpx.Response(200, content=b"x" * 3000, headers={"content-length": "3000"}))
    meta = civitai.resolve_version(civitai.CivitaiRef(version_id="42"), KEY)
    assert (meta["base_model"], meta["model_name"], meta["file_name"]) == ("MiniMax H3", "My LoRA",
                                                                          "my lora.safetensors")
    seen = []
    path = civitai.download("42", tmp_path, meta["file_name"], KEY, progress=lambda d, t: seen.append((d, t)))
    assert path.name == "my_lora.safetensors" and path.stat().st_size == 3000
    assert route.calls[0].request.headers["authorization"] == f"Bearer {KEY}"
    assert seen[-1] == (3000, 3000) and not list(tmp_path.glob("*.part"))


@respx.mock
@pytest.mark.parametrize("code,expected", [(401, "civitai_unavailable"), (403, "civitai_unavailable"),
                                           (404, "civitai_not_found"), (500, "civitai_unavailable")])
def test_error_codes_hide_the_key(tmp_path, code, expected):
    respx.get("https://civitai.com/api/download/models/9").mock(return_value=httpx.Response(code))
    with pytest.raises(civitai.CivitaiError) as exc:
        civitai.download("9", tmp_path, "f.safetensors", KEY)
    assert exc.value.error_code == expected and KEY not in exc.value.message
    assert not list(tmp_path.iterdir())  # no partial file left
