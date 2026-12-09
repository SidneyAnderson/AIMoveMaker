"""Hugging Face intake (IMPORT-02): references, file choice from the full file list, error codes, token handling."""
import hashlib

import httpx
import pytest
import respx

from backend.integrations import huggingface as hf

TOKEN = "test-hf-token-not-real"
API = "https://huggingface.co/api/models/{repo}/revision/{rev}"


@pytest.mark.parametrize("text, repo, rev, path, kind", [
    ("owner/repo", "owner/repo", "main", None, "repo"),
    ("https://huggingface.co/owner/repo", "owner/repo", "main", None, "repo"),
    ("https://huggingface.co/owner/repo/", "owner/repo", "main", None, "repo"),
    ("huggingface.co/owner/repo/blob/main/lora.safetensors", "owner/repo", "main", "lora.safetensors", "file"),
    ("https://hf.co/owner/repo/resolve/v2/sub/l.safetensors?download=true", "owner/repo", "v2", "sub/l.safetensors",
     "file"),
    ("https://huggingface.co/owner/repo/tree/abc123/transformer", "owner/repo", "abc123", "transformer", "folder"),
    ("https://huggingface.co/owner/repo/tree/main", "owner/repo", "main", None, "repo"),
])
def test_parse_reference(text, repo, rev, path, kind):
    r = hf.parse_reference(text)
    assert (r.repo_id, r.revision, r.path, r.kind) == (repo, rev, path, kind)


def test_parse_reference_bare_repo_with_file_and_revision():
    r = hf.parse_reference("owner/repo", "x.safetensors", "dev")
    assert (r.repo_id, r.revision, r.path, r.kind) == ("owner/repo", "dev", "x.safetensors", "file")


@pytest.mark.parametrize("text", ["", "https://example.com/owner/repo", "https://huggingface.co/datasets/a/b",
                                  "owner/repo/../../etc", "https://huggingface.co/owner/repo/blob/main/../x"])
def test_parse_reference_rejects(text):
    with pytest.raises(hf.HuggingFaceError) as exc:
        hf.parse_reference(text)
    assert exc.value.error_code == "hf_not_found"


def _info(siblings, **kw):
    return {"id": "owner/repo", "sha": "c0ffee", "gated": False, "tags": ["lora"],
            "cardData": {"base_model": "MiniMaxAI/MiniMax-H3", "instance_prompt": "SKS"}, "siblings": siblings, **kw}


def _sib(name, size=10, sha=None):
    s = {"rfilename": name, "size": size}
    if sha:
        s["lfs"] = {"sha256": sha, "size": size}
    return s


@respx.mock
def test_resolve_single_file_repo_reads_card_and_pins_the_commit():
    route = respx.get(API.format(repo="owner/repo", rev="main")).mock(return_value=httpx.Response(200, json=_info(
        [_sib("README.md"), _sib(".gitattributes"), _sib("my_lora.safetensors", 3000, "ab" * 32)])))
    respx.get("https://huggingface.co/owner/repo/resolve/c0ffee/README.md").mock(
        return_value=httpx.Response(200, text="---\nlicense: mit\n---\n# My LoRA\nA neon look for H3."))
    meta = hf.resolve(hf.parse_reference("owner/repo"), TOKEN)
    assert (meta["kind"], meta["path"], meta["sha"], meta["total_bytes"]) == ("file", "my_lora.safetensors", "c0ffee",
                                                                            3000)
    assert meta["files"][0]["sha256"] == "ab" * 32
    assert meta["base_model"] == "MiniMaxAI/MiniMax-H3" and meta["trained_words"] == ["SKS"]
    assert "neon look" in meta["card"]
    assert route.calls[0].request.headers["authorization"] == f"Bearer {TOKEN}"


@respx.mock
def test_resolve_asks_for_a_file_when_the_repo_has_several():
    respx.get(API.format(repo="owner/repo", rev="main")).mock(return_value=httpx.Response(200, json=_info(
        [_sib("a.safetensors", 2_000_000_000), _sib("b.safetensors", 5_000_000)])))
    with pytest.raises(hf.HuggingFaceError) as exc:
        hf.resolve(hf.parse_reference("owner/repo"), None)
    assert exc.value.error_code == "hf_choose_file"
    assert "a.safetensors (2.00 GB)" in exc.value.message and "b.safetensors (5.0 MB)" in exc.value.message


@respx.mock
def test_resolve_folder_takes_only_that_folder():
    respx.get(API.format(repo="owner/repo", rev="main")).mock(return_value=httpx.Response(200, json=_info(
        [_sib("transformer/config.json", 1), _sib("transformer/diffusion_pytorch_model.safetensors", 100),
         _sib("transformer_ref/config.json", 1), _sib("vae/diffusion_pytorch_model.safetensors", 500)])))
    meta = hf.resolve(hf.parse_reference("https://huggingface.co/owner/repo/tree/main/transformer"), None)
    assert meta["kind"] == "folder" and meta["total_bytes"] == 101
    assert [f["path"] for f in meta["files"]] == ["transformer/config.json",
                                                  "transformer/diffusion_pytorch_model.safetensors"]


@respx.mock
def test_resolve_refuses_a_folder_that_is_not_diffusers_and_a_non_safetensors_file():
    respx.get(API.format(repo="owner/repo", rev="main")).mock(return_value=httpx.Response(200, json=_info(
        [_sib("ckpt/model.safetensors"), _sib("model.bin")])))
    for text in ("https://huggingface.co/owner/repo/tree/main/ckpt", "https://huggingface.co/owner/repo/blob/main/model.bin",
                 "https://huggingface.co/owner/repo/blob/main/missing.safetensors"):
        with pytest.raises(hf.HuggingFaceError) as exc:
            hf.resolve(hf.parse_reference(text), None)
        assert exc.value.error_code == "hf_not_found"


@respx.mock
@pytest.mark.parametrize("status, headers, code", [
    (403, {"x-error-code": "GatedRepo"}, "hf_gated"),
    (401, {"x-error-code": "RepoNotFound"}, "hf_not_found"),
    (404, {"x-error-code": "RevisionNotFound"}, "hf_not_found"),
    (500, {}, "hf_unavailable"),
])
def test_error_codes_hide_the_token(status, headers, code):
    respx.get(API.format(repo="owner/repo", rev="main")).mock(return_value=httpx.Response(status, headers=headers))
    with pytest.raises(hf.HuggingFaceError) as exc:
        hf.resolve(hf.parse_reference("owner/repo"), TOKEN)
    assert exc.value.error_code == code and TOKEN not in exc.value.message


@respx.mock
def test_download_checks_sha_and_does_not_send_the_token_to_the_cdn(tmp_path):
    body = b"w" * 4096
    meta = {"repo_id": "owner/repo", "sha": "c0ffee", "kind": "file", "path": "l.safetensors", "total_bytes": 4096,
            "files": [{"path": "l.safetensors", "size": 4096, "sha256": hashlib.sha256(body).hexdigest()}]}
    respx.get("https://huggingface.co/owner/repo/resolve/c0ffee/l.safetensors").mock(
        return_value=httpx.Response(302, headers={"location": "https://cdn-lfs.hf.co/signed/l?sig=1"}))
    cdn = respx.get("https://cdn-lfs.hf.co/signed/l").mock(return_value=httpx.Response(200, content=body))
    seen = []
    path = hf.download(meta, tmp_path, TOKEN, progress=lambda d, t: seen.append((d, t)))
    assert path == tmp_path / "l.safetensors" and path.read_bytes() == body
    assert "authorization" not in cdn.calls[0].request.headers  # signed CDN URL; the token stays on huggingface.co
    assert seen[-1] == (4096, 4096) and not list(tmp_path.glob("*.part"))

    meta["files"][0]["sha256"] = "00" * 32
    with pytest.raises(hf.HuggingFaceError) as exc:
        hf.download(meta, tmp_path / "again", TOKEN)
    assert exc.value.error_code == "hf_unavailable" and not list((tmp_path / "again").rglob("*.part"))


@respx.mock
def test_download_folder_keeps_the_layout(tmp_path):
    meta = {"repo_id": "owner/repo", "sha": "c0ffee", "kind": "folder", "path": "transformer", "total_bytes": 3,
            "files": [{"path": "transformer/config.json", "size": 2, "sha256": None},
                      {"path": "transformer/diffusion_pytorch_model.safetensors", "size": 1, "sha256": None}]}
    respx.get("https://huggingface.co/owner/repo/resolve/c0ffee/transformer/config.json").mock(
        return_value=httpx.Response(200, content=b"{}"))
    respx.get("https://huggingface.co/owner/repo/resolve/c0ffee/transformer/diffusion_pytorch_model.safetensors").mock(
        return_value=httpx.Response(200, content=b"x"))
    out = hf.download(meta, tmp_path, None)
    assert out == tmp_path / "transformer" and (out / "config.json").read_bytes() == b"{}"
