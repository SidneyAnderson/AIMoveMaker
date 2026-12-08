"""Civitai intake for Import Model (PRD addendum v1.4 IMPORT-02, IMPORT-03, A6.6).

Server-side only. The key comes from the secrets store (A4.5: process env > the importing user's override > Admin
.env), is sent as an `Authorization: Bearer` header, and is never logged, returned or written to a file. Downloads
land in the import staging directory, never in the live library.
"""
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

API = "https://civitai.com/api/v1"
DOWNLOAD = "https://civitai.com/api/download/models/{version_id}"
USER_AGENT = "aimoviemaker-import/1.0"


class CivitaiError(Exception):
    def __init__(self, error_code: str, message: str):
        super().__init__(message)
        self.error_code = error_code
        self.message = message


@dataclass
class CivitaiRef:
    model_id: str | None = None
    version_id: str | None = None
    file_id: str | None = None  # `?fileId=` on a download URL: one specific file of a multi-file version


# civitai.com (SFW site) and civitai.red (NSFW site) serve the same models; both, with or without "www.", are accepted:
# model pages, download links (/api/download/models/<version>) and API links (/api/v1/models/<id>,
# /api/v1/model-versions/<version>).
_URL = re.compile(r"(?:^|://|//|@)(?:www\.)?civitai\.(?:com|red)/"
                  r"(?:models/(?P<model>\d+)(?:[/?#][^#]*)?"
                  r"|api/download/models/(?P<v2>\d+)"
                  r"|api/v1/models/(?P<model_api>\d+)"
                  r"|api/v1/model-versions/(?P<v3>\d+))", re.IGNORECASE)
_VERSION_Q = re.compile(r"[?&]modelVersionId=(\d+)")

# Source domains for the rating fallback (owner request December 8, 2026): civitai.red is the NSFW site, civitai.com
# the SFW site.
NSFW_DOMAINS = frozenset({"civitai.red"})
SFW_DOMAINS = frozenset({"civitai.com"})
_HOST = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:[^@/?#]*@)?(?:www\.)?(civitai\.(?:com|red))(?=[:/?#]|$)",
                   re.IGNORECASE)


def source_domain(url: str | None) -> str | None:
    """"civitai.red" or "civitai.com" when `url` is on that site (www. ignored); None otherwise."""
    if not url:
        return None
    m = _HOST.match(url.strip())
    return m.group(1).lower() if m else None


def parse_reference(url: str | None = None, model_id: str | None = None, version_id: str | None = None) -> CivitaiRef:
    """Accept a Civitai model URL, a download URL, or explicit ids (IMPORT-02 a)."""
    if url:
        m = _URL.search(url)
        if not m:
            raise CivitaiError("civitai_not_found", "That does not look like a Civitai model or download URL.")
        fid = re.search(r"[?&]fileId=(\d+)", url)
        vq = _VERSION_Q.search(url) if (m.group("model") or m.group("model_api")) else None
        return CivitaiRef(model_id=m.group("model") or m.group("model_api") or model_id,
                          version_id=(vq.group(1) if vq else None) or m.group("v2") or m.group("v3") or version_id,
                          file_id=fid.group(1) if fid else None)
    if not (model_id or version_id):
        raise CivitaiError("civitai_not_found", "A Civitai URL, model id or version id is required.")
    return CivitaiRef(model_id=model_id, version_id=version_id)


def _headers(api_key: str | None) -> dict:
    h = {"User-Agent": USER_AGENT}
    if api_key:
        h["Authorization"] = f"Bearer {api_key}"
    return h


def _raise_for(resp: httpx.Response) -> None:
    if resp.status_code in (401, 403):
        raise CivitaiError("civitai_unavailable", "Civitai refused the request (sign-in or API key required).")
    if resp.status_code == 404:
        raise CivitaiError("civitai_not_found", "Civitai has no such model or version.")
    if resp.status_code >= 400:
        raise CivitaiError("civitai_unavailable", f"Civitai returned HTTP {resp.status_code}.")


def resolve_version(ref: CivitaiRef, api_key: str | None, client: httpx.Client | None = None) -> dict:
    """Version metadata: id, name, baseModel, primary file (name, sizeKB, format), trained words, description."""
    own = client is None
    client = client or httpx.Client(timeout=30, follow_redirects=True)
    try:
        if not ref.version_id:
            resp = client.get(f"{API}/models/{ref.model_id}", params={"nsfw": "true"}, headers=_headers(api_key))
            _raise_for(resp)
            versions = resp.json().get("modelVersions") or []
            if not versions:
                raise CivitaiError("civitai_not_found", "That Civitai model has no versions.")
            ref.version_id = str(versions[0]["id"])
        resp = client.get(f"{API}/model-versions/{ref.version_id}", headers=_headers(api_key))
        _raise_for(resp)
        data = resp.json()
    finally:
        if own:
            client.close()
    files = data.get("files") or []
    primary = next((f for f in files if f.get("primary")), files[0] if files else {})
    if ref.file_id:
        primary = next((f for f in files if str(f.get("id")) == str(ref.file_id)), None)
        if primary is None:
            raise CivitaiError("civitai_not_found", f"Version {ref.version_id} has no file {ref.file_id}.")
    return {
        "version_id": str(data.get("id", ref.version_id)), "model_id": str(data.get("modelId", ref.model_id or "")),
        "version_name": data.get("name"), "base_model": data.get("baseModel"),
        "file_name": primary.get("name"), "size_kb": primary.get("sizeKB"),
        "file_id": str(primary["id"]) if primary.get("id") is not None else None,
        "sha256": ((primary.get("hashes") or {}).get("SHA256") or "").lower() or None,
        "format": (primary.get("metadata") or {}).get("format"),
        "trained_words": data.get("trainedWords") or [], "description": (data.get("description") or "")[:4000],
        "model_name": (data.get("model") or {}).get("name"), "model_type": (data.get("model") or {}).get("type"),
        # Content rating data (owner request December 8, 2026): the creator's NSFW flag, the version's nsfwLevel bit
        # mask, and the example images (url, level, type) that previews are picked from.
        # The card's own NSFW flag: True / False as Civitai returns it, None when the response has no such field
        # (then the source domain decides; see backend/lora_rating.py).
        "model_nsfw": _card_nsfw(data), "nsfw_level": data.get("nsfwLevel"),
        "images": [{"url": i["url"], "nsfwLevel": i.get("nsfwLevel"), "type": i.get("type") or "image",
                    "width": i.get("width"), "height": i.get("height")}
                   for i in (data.get("images") or []) if i.get("url")][:40],
    }


def _card_nsfw(data: dict) -> bool | None:
    """The model card's `nsfw` boolean from a version response (`model.nsfw`) or a model response (`nsfw`)."""
    model = data.get("model")
    if isinstance(model, dict) and isinstance(model.get("nsfw"), bool):
        return model["nsfw"]
    if isinstance(data.get("nsfw"), bool) and "modelVersions" in data:
        return data["nsfw"]
    return None


def download(version_id: str, dest_dir: Path, file_name: str | None, api_key: str | None,
             progress: Callable[[int, int | None], None] | None = None, client: httpx.Client | None = None,
             file_id: str | None = None) -> Path:
    """Stream a version's primary file into `dest_dir` (staging). Writes to a .part file, renamed when complete."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", file_name or f"civitai_{version_id}.safetensors")[:200]
    final = dest_dir / safe
    part = final.with_name(final.name + ".part")
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(60, read=300), follow_redirects=True)
    try:
        url = DOWNLOAD.format(version_id=version_id)
        with client.stream("GET", url, params={"fileId": file_id} if file_id else None,
                           headers=_headers(api_key)) as resp:
            _raise_for(resp)
            total = int(resp.headers.get("content-length") or 0) or None
            done = 0
            with open(part, "wb") as fh:
                for chunk in resp.iter_bytes(1 << 20):
                    fh.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
        part.replace(final)
        return final
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    finally:
        if own:
            client.close()


MAX_PREVIEW_BYTES = 8 * 1024 * 1024


def fetch_preview(url: str, client: httpx.Client | None = None) -> tuple[bytes, str]:
    """Download one still preview (a Civitai CDN image URL). Returns (bytes, media type). The API key is not sent:
    the image CDN is public. Raises CivitaiError when the response is not a small image."""
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(30, read=60), follow_redirects=True)
    try:
        resp = client.get(url, headers={"User-Agent": USER_AGENT})
        _raise_for(resp)
        ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        if not ctype.startswith("image/") or len(resp.content) > MAX_PREVIEW_BYTES or not resp.content:
            raise CivitaiError("civitai_unavailable", "Civitai did not return a usable preview image.")
        return resp.content, ctype
    finally:
        if own:
            client.close()
