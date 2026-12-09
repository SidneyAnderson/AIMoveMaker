"""Hugging Face intake for Import Model (PRD addendum v1.4 IMPORT-02: "HuggingFace repo intake ... SHOULD enter the
same pipeline"; source enum `huggingface`, A6.4).

Accepted references (model repositories only):
- a file page or download link: `huggingface.co/<owner>/<repo>/blob/<rev>/<path>.safetensors` (or `/resolve/`);
- a folder link: `huggingface.co/<owner>/<repo>/tree/<rev>/<folder>` for a Diffusers component folder (for example
  an H3 `transformer/` with its `config.json`);
- a repository link or a bare `<owner>/<repo>`: used when the repository holds exactly one `.safetensors` file,
  otherwise the import fails and lists the files so the user can paste the one they want.

What is downloaded is chosen from the repository's full file list before anything is fetched (AGENTS.md rule 6a:
never pattern-download blind; MiniMaxAI/MiniMax-H3 alone is about 500 GB). Server-side only. The token comes from
the secrets store (`HF_TOKEN`), is sent only as an `Authorization: Bearer` header to huggingface.co (httpx drops it on
the redirect to the file CDN), and is never logged, returned or written to a file. A gated repository whose license
the token's account has not accepted fails with `hf_gated`; there is no workaround (AGENTS.md, gated models).
Downloads land in the import staging directory, never in the live library.
"""
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable

import httpx

HUB = "https://huggingface.co"
USER_AGENT = "aimoviemaker-import/1.0"
MAX_CARD_BYTES = 64 * 1024
_REPO = r"(?P<repo>[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*)"
_URL = re.compile(r"^(?:https?://)?(?:www\.)?(?:huggingface\.co|hf\.co)/" + _REPO +
                  r"(?:/(?P<kind>blob|resolve|tree)/(?P<rev>[^/?#]+)(?:/(?P<path>[^?#]*))?)?/?(?:[?#].*)?$")
_BARE = re.compile(r"^" + _REPO + r"$")
NOT_MODEL_REPOS = ("datasets", "spaces", "docs", "models", "collections", "papers", "organizations")


class HuggingFaceError(Exception):
    def __init__(self, error_code: str, message: str):
        super().__init__(message)
        self.error_code = error_code
        self.message = message


@dataclass
class HfRef:
    repo_id: str
    revision: str = "main"
    path: str | None = None      # a file or a folder inside the repository
    kind: str = "repo"           # "repo", "file" or "folder"


def parse_reference(url: str | None = None, filename: str | None = None, revision: str | None = None) -> HfRef:
    """Parse a huggingface.co link or `<owner>/<repo>`. `filename` / `revision` refine a bare repository id."""
    text = (url or "").strip()
    if not text:
        raise HuggingFaceError("hf_not_found", "A Hugging Face model link or <owner>/<repo> is required.")
    m = _URL.match(text) or _BARE.match(text)
    if not m:
        raise HuggingFaceError("hf_not_found", "That does not look like a Hugging Face model link or <owner>/<repo>.")
    repo = m.group("repo")
    if repo.split("/")[0] in NOT_MODEL_REPOS:
        raise HuggingFaceError("hf_not_found", "Only Hugging Face model repositories can be imported "
                                               "(not datasets or Spaces).")
    groups = m.groupdict()
    kind_word, rev = groups.get("kind"), groups.get("rev")
    path = (groups.get("path") or "").strip("/") or None
    path = path or ((filename or "").strip("/") or None)
    _check_safe(path)
    if kind_word in ("blob", "resolve") and path:
        kind = "file"
    elif kind_word == "tree":
        kind = "folder" if path else "repo"
    elif path:  # a bare repo id plus a file name
        kind = "file"
    else:
        kind = "repo"
    return HfRef(repo_id=repo, revision=rev or (revision or "").strip() or "main", path=path, kind=kind)


def _check_safe(path: str | None) -> None:
    if path and (path.startswith("/") or any(part in ("..", "") for part in PurePosixPath(path).parts)):
        raise HuggingFaceError("hf_not_found", "That file path is not valid.")


def _headers(token: str | None) -> dict:
    h = {"User-Agent": USER_AGENT}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _raise_for(resp: httpx.Response, repo_id: str, token: str | None) -> None:
    if resp.status_code < 400:
        return
    code = resp.headers.get("x-error-code", "")
    if code == "GatedRepo" or (resp.status_code == 403 and "gated" in (resp.headers.get("x-error-message", "") or
                                                                         "").lower()):
        raise HuggingFaceError("hf_gated", f"{repo_id} is gated. Accept its license on huggingface.co while signed in "
                                           "to the account whose token is set as HF_TOKEN, then import again.")
    if code == "RevisionNotFound":
        raise HuggingFaceError("hf_not_found", f"{repo_id} has no such branch, tag or commit.")
    if code == "EntryNotFound":
        raise HuggingFaceError("hf_not_found", f"{repo_id} has no such file.")
    if resp.status_code in (401, 404) or code == "RepoNotFound":
        hint = "" if token else " If it is private, set HF_TOKEN in Settings."
        raise HuggingFaceError("hf_not_found", f"Hugging Face has no model {repo_id} that this server can read.{hint}")
    if resp.status_code == 403:
        raise HuggingFaceError("hf_unavailable", f"Hugging Face refused access to {repo_id} (HTTP 403).")
    raise HuggingFaceError("hf_unavailable", f"Hugging Face returned HTTP {resp.status_code}.")


def _size(sibling: dict) -> int:
    return int((sibling.get("lfs") or {}).get("size") or sibling.get("size") or 0)


def _gb(n: int) -> str:
    return f"{n / 1e9:.2f} GB" if n >= 1e8 else f"{n / 1e6:.1f} MB"


def _select(ref: HfRef, siblings: list[dict]) -> tuple[str, list[dict]]:
    """Pick the files to fetch from the repository's full file list. Returns (kind, files)."""
    by_name = {s["rfilename"]: s for s in siblings if s.get("rfilename")}
    for name in by_name:
        _check_safe(name)
    if ref.kind == "file":
        if ref.path in by_name:
            if not ref.path.endswith(".safetensors"):
                raise HuggingFaceError("hf_not_found", "Only .safetensors files (or a Diffusers folder) can be "
                                                       "imported.")
            return "file", [by_name[ref.path]]
        if not any(n.startswith(ref.path + "/") for n in by_name):
            raise HuggingFaceError("hf_not_found", f"{ref.repo_id} has no file {ref.path}.")
        ref.kind = "folder"  # a bare repo id plus a folder name
    if ref.kind == "folder":
        files = [s for n, s in by_name.items() if n.startswith(ref.path + "/")]
        if not files:
            raise HuggingFaceError("hf_not_found", f"{ref.repo_id} has no folder {ref.path}.")
        names = {n[len(ref.path) + 1:] for n in by_name if n.startswith(ref.path + "/")}
        if "config.json" not in names or not any(n.endswith(".safetensors") for n in names):
            raise HuggingFaceError("hf_not_found", f"{ref.path}/ is not a Diffusers folder (it needs config.json and "
                                                   ".safetensors weights). Link one .safetensors file instead.")
        return "folder", sorted(files, key=lambda s: s["rfilename"])
    weights = [s for n, s in by_name.items() if n.endswith(".safetensors")]
    if len(weights) == 1:
        return "file", weights
    if not weights:
        raise HuggingFaceError("hf_not_found", f"{ref.repo_id} has no .safetensors file to import.")
    listed = "; ".join(f"{s['rfilename']} ({_gb(_size(s))})" for s in sorted(weights, key=lambda s: s["rfilename"])[:8])
    more = f" and {len(weights) - 8} more" if len(weights) > 8 else ""
    raise HuggingFaceError("hf_choose_file", f"{ref.repo_id} has {len(weights)} .safetensors files: {listed}{more}. "
                                             "Paste the link to the one you want (its page on huggingface.co), or a "
                                             "folder link (tree/...) for a Diffusers transformer folder.")


def resolve(ref: HfRef, token: str | None, client: httpx.Client | None = None) -> dict:
    """Repository metadata and the files to fetch: repo id, pinned commit, gated flag, base model, trigger words, the
    model card text (Markdown, for the description) and each chosen file's path, size and SHA-256."""
    own = client is None
    client = client or httpx.Client(timeout=30, follow_redirects=True)
    try:
        resp = client.get(f"{HUB}/api/models/{ref.repo_id}/revision/{ref.revision}", params={"blobs": "true"},
                          headers=_headers(token))
        _raise_for(resp, ref.repo_id, token)
        info = resp.json()
        kind, files = _select(ref, info.get("siblings") or [])
        sha = info.get("sha") or ref.revision
        card = ""
        if any(s.get("rfilename") == "README.md" for s in info.get("siblings") or []):
            try:
                r = client.get(f"{HUB}/{ref.repo_id}/resolve/{sha}/README.md", headers=_headers(token))
                if r.status_code == 200:
                    card = r.content[:MAX_CARD_BYTES].decode("utf-8", errors="replace")
            except httpx.HTTPError:
                card = ""  # the card only feeds the description; never fail the import for it
    finally:
        if own:
            client.close()
    data = info.get("cardData") or {}
    base = data.get("base_model")
    base = base[0] if isinstance(base, list) and base else base
    words = data.get("instance_prompt") or data.get("trigger_words") or data.get("trigger_word") or []
    words = [words] if isinstance(words, str) else [w for w in words if isinstance(w, str)]
    chosen = [{"path": s["rfilename"], "size": _size(s), "sha256": ((s.get("lfs") or {}).get("sha256") or None)}
              for s in files]
    return {
        "repo_id": info.get("id") or ref.repo_id, "revision": ref.revision, "sha": sha, "kind": kind,
        "path": ref.path if kind == "folder" else chosen[0]["path"], "files": chosen,
        "total_bytes": sum(f["size"] for f in chosen), "gated": info.get("gated") or False,
        "private": bool(info.get("private")), "base_model": base if isinstance(base, str) else None,
        "license": data.get("license"), "tags": (info.get("tags") or [])[:40], "trained_words": words[:20],
        "card": card,
    }


def file_url(repo_id: str, sha: str, path: str) -> str:
    return f"{HUB}/{repo_id}/resolve/{sha}/{path}"


def download(meta: dict, dest_dir: Path, token: str | None,
             progress: Callable[[int, int | None], None] | None = None,
             client: httpx.Client | None = None) -> Path:
    """Stream the chosen files into `dest_dir` (staging), each through a .part file, and check each SHA-256 that Hugging
    Face lists. Returns the file (single-file import) or the folder (`dest_dir/<folder>`)."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    total = meta.get("total_bytes") or None
    done = 0
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(60, read=300), follow_redirects=True)
    written: list[Path] = []
    try:
        for f in meta["files"]:
            _check_safe(f["path"])
            rel = PurePosixPath(f["path"])
            final = dest_dir / (Path(*rel.parts) if meta["kind"] == "folder" else rel.name)
            final.parent.mkdir(parents=True, exist_ok=True)
            part = final.with_name(final.name + ".part")
            digest = hashlib.sha256()
            with client.stream("GET", file_url(meta["repo_id"], meta["sha"], f["path"]),
                               headers=_headers(token)) as resp:
                _raise_for(resp, meta["repo_id"], token)
                with open(part, "wb") as fh:
                    for chunk in resp.iter_bytes(1 << 20):
                        fh.write(chunk)
                        digest.update(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, total)
            got = digest.hexdigest()
            if f.get("sha256") and got != f["sha256"]:
                part.unlink(missing_ok=True)
                raise HuggingFaceError("hf_unavailable", f"The download of {f['path']} has SHA-256 {got[:12]}, not "
                                                         f"Hugging Face's {f['sha256'][:12]}.")
            part.replace(final)
            written.append(final)
        if meta["kind"] == "folder":
            return dest_dir / Path(*PurePosixPath(meta["path"]).parts)
        return written[0]
    except BaseException:
        for p in dest_dir.rglob("*.part"):
            p.unlink(missing_ok=True)
        raise
    finally:
        if own:
            client.close()
