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


@respx.mock
def test_file_id_picks_that_file_not_the_primary(tmp_path):
    """A download URL with ?fileId= (Civitai retro-fantasy: the primary file is an earlier training checkpoint)."""
    r = civitai.parse_reference("https://civitai.com/api/download/models/3388934?fileId=3278075")
    assert (r.version_id, r.file_id) == ("3388934", "3278075")
    respx.get("https://civitai.com/api/v1/model-versions/3388934").mock(return_value=httpx.Response(200, json={
        "id": 3388934, "modelId": 2988830, "name": "v1.0", "baseModel": "MiniMax H3",
        "files": [{"id": 3278858, "name": "retro-fantasy-step00003750.safetensors", "primary": True,
                   "hashes": {"SHA256": "48C1"}},
                  {"id": 3278075, "name": "retro-fantasy.safetensors", "primary": False,
                   "hashes": {"SHA256": "27EF"}}],
        "model": {"name": "Retro", "type": "LORA"}}))
    meta = civitai.resolve_version(r, KEY)
    assert (meta["file_name"], meta["file_id"], meta["sha256"]) == ("retro-fantasy.safetensors", "3278075", "27ef")
    route = respx.get("https://civitai.com/api/download/models/3388934").mock(
        return_value=httpx.Response(200, content=b"y" * 10))
    path = civitai.download("3388934", tmp_path, meta["file_name"], KEY, file_id=meta["file_id"])
    assert path.name == "retro-fantasy.safetensors" and route.calls[0].request.url.params["fileId"] == "3278075"
    with pytest.raises(civitai.CivitaiError):
        civitai.resolve_version(civitai.CivitaiRef(version_id="3388934", file_id="1"), KEY)


@pytest.mark.parametrize("url,model,version", [
    ("https://civitai.com/models/2988830", "2988830", None),
    ("https://civitai.red/models/2988830/retro-fantasy?modelVersionId=3388934", "2988830", "3388934"),
    ("https://www.civitai.red/models/2988830", "2988830", None),
    ("civitai.red/models/2988830", "2988830", None),
    ("https://civitai.red/api/download/models/3388934?fileId=5", None, "3388934"),
    ("https://civitai.com/api/download/models/3388934", None, "3388934"),
    ("https://civitai.red/api/v1/models/2988830", "2988830", None),
    ("https://civitai.red/api/v1/model-versions/3388934", None, "3388934"),
    ("https://civitai.com/api/v1/model-versions/3388934", None, "3388934"),
])
def test_civitai_com_and_red_links_parse_the_same(url, model, version):
    from backend.integrations.civitai import parse_reference

    ref = parse_reference(url)
    assert (ref.model_id, ref.version_id) == (model, version)


@pytest.mark.parametrize("url,domain", [
    ("https://civitai.red/models/1", "civitai.red"), ("https://www.civitai.red/models/1", "civitai.red"),
    ("civitai.com/models/1", "civitai.com"), ("https://CIVITAI.COM/api/download/models/2", "civitai.com"),
    ("https://example.com/civitai.red/models/1", None), ("https://civitai.com.evil.test/models/1", None),
    ("/local/file.safetensors", None), (None, None),
])
def test_source_domain(url, domain):
    from backend.integrations.civitai import source_domain

    assert source_domain(url) == domain


def test_resolve_version_keeps_a_missing_card_flag_as_none():
    import respx
    from backend.integrations import civitai

    with respx.mock:
        respx.get("https://civitai.com/api/v1/model-versions/1").mock(
            return_value=httpx.Response(200, json={"id": 1, "modelId": 2, "model": {"name": "m"}, "files": []}))
        respx.get("https://civitai.com/api/v1/model-versions/3").mock(
            return_value=httpx.Response(200, json={"id": 3, "modelId": 2, "model": {"name": "m", "nsfw": False},
                                                   "files": []}))
        assert civitai.resolve_version(civitai.CivitaiRef(version_id="1"), None)["model_nsfw"] is None
        assert civitai.resolve_version(civitai.CivitaiRef(version_id="3"), None)["model_nsfw"] is False
