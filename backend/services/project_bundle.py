"""Project bundles: Save As / Export Project and Load / Import Project (owner request, December 7, 2026).

Bundle format (schema_version 1)
--------------------------------
A zip file (``<title>.aimm.zip``) with exactly:

- ``manifest.json``: {"format": "aimm-project-bundle", "schema_version": 1, "exported_at", "app": {...},
  "project_id", "tables": {table: [row, ...]}, "files": [{"asset_id", "path", "sha256", "size"}],
  "missing_files": [asset_id, ...], "external_refs": {...}}
- ``assets/<asset_id><ext>``: every asset file the project owns (stills, inpaint/outpaint results, clips, audio,
  TTS, exports), stored uncompressed (media is already compressed).

``tables`` holds every column of every row the project owns, found from the schema: the project, storyboard and
keyframes, timeline, tracks, video and audio clips, caption cues, assets (with versions and lineage), jobs (so
lineage keeps its job), batches, characters and their LoRA links, and any table added later that hangs off one of
those (audio mixes, text callouts). Users, snapshots, notifications, members, handoffs and the model/LoRA
registries are not bundled; references to the registries are recorded in ``external_refs`` by key and resolved on
import (model weights are never put in a bundle). Asset rows carry ``bundle_path`` instead of a machine path.

Import gives every row a new id (so a bundle can be loaded next to its source project), rewrites every reference
(foreign keys and ids inside JSON such as character_ids, reference_asset_ids or lineage inputs), writes the files
under STORAGE_BASE_PATH/assets/<new project id>/ and verifies each file's SHA-256. Exporting the imported project
gives the same tables and files once the id map is applied: the round trip is lossless.

Safety: only ``manifest.json`` and flat ``assets/<safe name>`` entries are accepted (no absolute paths, ``..``,
backslashes, directories or symlinks: no zip-slip); entry count, manifest size, total size and per-entry compression
ratio are capped; files are streamed to their own computed path, never extracted with extractall; an unknown
format or schema_version is refused with a clear error before anything is written.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
import zipfile
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import JSON, Date, DateTime, Numeric, insert, select
from sqlalchemy.exc import DBAPIError, StatementError
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.database import Base

FORMAT = "aimm-project-bundle"
SCHEMA_VERSION = 1
SUPPORTED_SCHEMA_VERSIONS = (1,)
MANIFEST = "manifest.json"
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")

# Tables that are never bundled even though they reference a project or a bundled row.
EXCLUDED_TABLES = {
    "users", "settings", "oauth_identities", "user_invites", "snapshots", "notifications", "project_members",
    "handoff_records", "prompt_history", "prompt_templates", "model_imports", "model_scan_findings",
    "model_scan_roots", "model_registry", "lora_registry", "workflow_profiles",
}
# Referenced but not bundled. users -> the importing user; the rest are matched by id, then by key.
EXTERNAL_TABLES = {"users", "model_registry", "lora_registry", "workflow_profiles"}
_EXTERNAL_KEYS = {"model_registry": "machine_key", "workflow_profiles": "profile_key", "lora_registry": "name"}


class BundleError(Exception):
    def __init__(self, status: int, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.status, self.code, self.message, self.detail = status, code, message, detail or {}


# --------------------------------------------------------------------------- schema discovery

def _fk_target(col) -> str | None:
    fks = list(col.foreign_keys)
    return fks[0].column.table.name if fks else None


def bundled_tables() -> list[tuple]:
    """(table, owner column, owner table) in insert order. A table is bundled when it has a project_id column or a
    required foreign key to a bundled table."""
    import backend.models  # noqa: F401 - register every model

    owners: dict[str, tuple[str, str] | None] = {"projects": None}
    changed = True
    while changed:
        changed = False
        for t in Base.metadata.sorted_tables:
            if t.name in owners or t.name in EXCLUDED_TABLES:
                continue
            for col in t.columns:
                target = _fk_target(col)
                if target in owners and target != t.name and (not col.nullable or col.name == "project_id"):
                    owners[t.name] = (col.name, target)
                    changed = True
                    break
    return [(t, *(owners[t.name] or (None, None))) for t in Base.metadata.sorted_tables if t.name in owners]


def _encode(value, coltype):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _decode(value, coltype):
    if value is None:
        return None
    if isinstance(coltype, DateTime) and isinstance(value, str):
        return datetime.fromisoformat(value)
    if isinstance(coltype, Date) and isinstance(value, str):
        return date.fromisoformat(value)
    if isinstance(coltype, Numeric) and isinstance(value, str):
        return Decimal(value)
    return value


def _row(table, mapping) -> dict:
    return {c.name: _encode(mapping[c.name], c.type) for c in table.columns}


# --------------------------------------------------------------------------- export

def collect(session: Session, project_id: str) -> dict:
    """Every row the project owns, by table, plus external references."""
    from backend.models.project import Project

    if session.get(Project, project_id) is None:
        raise BundleError(404, "not_found", "Project not found.")
    rows: dict[str, list[dict]] = {}
    ids: dict[str, set] = {}
    plan = bundled_tables()
    for table, owner_col, owner_table in plan:
        if owner_col is None:
            q = select(table).where(table.c.id == project_id)
        else:
            parent_ids = ids.get(owner_table, set())
            if not parent_ids:
                rows[table.name], ids[table.name] = [], set()
                continue
            q = select(table).where(table.c[owner_col].in_(parent_ids))
        found = [_row(table, r) for r in session.execute(q).mappings()]
        rows[table.name] = found
        ids[table.name] = {r["id"] for r in found if "id" in r}

    # Global characters (no project) that the project's stills or shots name.
    if "characters" in rows:
        named = set()
        for tname in ("keyframes", "video_clips"):
            for r in rows.get(tname, []):
                named.update(r.get("character_ids") or [])
        missing = named - ids["characters"]
        if missing:
            table = Base.metadata.tables["characters"]
            extra = [_row(table, r) for r in session.execute(select(table).where(table.c.id.in_(missing))).mappings()]
            rows["characters"] += extra
            ids["characters"] |= {r["id"] for r in extra}
            cl = Base.metadata.tables.get("character_loras")
            if cl is not None and "character_loras" in rows:
                rows["character_loras"] += [_row(cl, r) for r in session.execute(
                    select(cl).where(cl.c.character_id.in_({r["id"] for r in extra}))).mappings()]

    external: dict[str, dict] = {t: {} for t in EXTERNAL_TABLES}
    for table, _, _ in plan:
        for col in table.columns:
            target = _fk_target(col)
            if target not in EXTERNAL_TABLES:
                continue
            for r in rows[table.name]:
                v = r.get(col.name)
                if v and v not in external[target]:
                    external[target][v] = None
    for tname, key in _EXTERNAL_KEYS.items():
        if external[tname]:
            t = Base.metadata.tables[tname]
            for r in session.execute(select(t.c.id, t.c[key]).where(t.c.id.in_(list(external[tname])))):
                external[tname][r[0]] = r[1]
    external["users"] = {k: None for k in external["users"]}
    for name in rows:
        rows[name].sort(key=lambda r: str(r.get("id", "")))
    return {"tables": rows, "external_refs": external}


def _alembic_revision(session: Session) -> str | None:
    try:
        return session.execute(select(Base.metadata.tables["alembic_version"].c.version_num)).scalar()
    except Exception:  # noqa: BLE001 - not a model table
        try:
            from sqlalchemy import text

            return session.execute(text("SELECT version_num FROM alembic_version")).scalar()
        except Exception:  # noqa: BLE001
            return None


def build_manifest(session: Session, project_id: str) -> tuple[dict, list[tuple[str, str]]]:
    """The manifest and the (source path, bundle path) list of files to pack."""
    data = collect(session, project_id)
    files, missing, pack = [], [], []
    for row in data["tables"].get("assets", []):
        path = row.pop("storage_path", None)
        row.pop("thumbnail_path", None)
        ext = os.path.splitext(path or "")[1].lower()
        ext = ext if re.fullmatch(r"\.[a-z0-9]{1,8}", ext or "") else ".bin"
        bundle_path = f"assets/{row['id']}{ext}"
        row["bundle_path"] = bundle_path
        if path and os.path.isfile(path):
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            files.append({"asset_id": row["id"], "path": bundle_path, "sha256": h.hexdigest(),
                          "size": os.path.getsize(path)})
            pack.append((path, bundle_path))
        else:
            missing.append(row["id"])
    files.sort(key=lambda f: f["path"])
    manifest = {
        "format": FORMAT, "schema_version": SCHEMA_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "app": {"name": "AIMoveMaker Movie Maker", "alembic_revision": _alembic_revision(session)},
        "project_id": project_id, "tables": data["tables"], "files": files, "missing_files": sorted(missing),
        "external_refs": data["external_refs"],
    }
    return manifest, pack


def write_bundle(session: Session, project_id: str, out_path: str) -> dict:
    manifest, pack = build_manifest(session, project_id)
    tmp = out_path + ".part"
    with zipfile.ZipFile(tmp, "w", allowZip64=True) as zf:
        zf.writestr(MANIFEST, json.dumps(manifest, indent=1, sort_keys=True, default=str),
                    compress_type=zipfile.ZIP_DEFLATED)
        for src, arc in pack:
            zf.write(src, arc, compress_type=zipfile.ZIP_STORED)
    os.replace(tmp, out_path)
    return manifest


# --------------------------------------------------------------------------- validation

def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return stat.S_ISLNK(info.external_attr >> 16)


def validate_zip(zf: zipfile.ZipFile, zip_size: int) -> dict:
    """Check the archive's shape and limits and return the parsed manifest. Raises BundleError."""
    s = get_settings()
    if zip_size > s.BUNDLE_MAX_BYTES:
        raise BundleError(413, "bundle_too_large", "The bundle is larger than this Movie Maker accepts.",
                          {"size": zip_size, "limit": s.BUNDLE_MAX_BYTES})
    infos = zf.infolist()
    if len(infos) > s.BUNDLE_MAX_ENTRIES:
        raise BundleError(413, "bundle_too_many_files", "The bundle has too many files.",
                          {"entries": len(infos), "limit": s.BUNDLE_MAX_ENTRIES})
    total = 0
    names = set()
    for info in infos:
        name = info.filename
        bad = (name.startswith(("/", "\\")) or "\\" in name or ".." in name.split("/") or ":" in name
               or info.is_dir() or _is_symlink(info) or name in names)
        if not bad and name != MANIFEST:
            parts = name.split("/")
            bad = len(parts) != 2 or parts[0] != "assets" or not _SAFE_NAME.match(parts[1])
        if bad:
            raise BundleError(422, "bundle_unsafe_path", "The bundle contains a file outside the allowed layout.",
                              {"entry": name[:300]})
        names.add(name)
        total += info.file_size
        if info.compress_size and info.file_size > 1024 * 1024 and \
                info.file_size / max(info.compress_size, 1) > s.BUNDLE_MAX_COMPRESSION_RATIO:
            raise BundleError(422, "bundle_compression_ratio", "A file in the bundle is compressed suspiciously far.",
                              {"entry": name[:300]})
    if total > s.BUNDLE_MAX_BYTES:
        raise BundleError(413, "bundle_too_large", "The bundle's files are larger than this Movie Maker accepts.",
                          {"size": total, "limit": s.BUNDLE_MAX_BYTES})
    if MANIFEST not in names:
        raise BundleError(422, "bundle_invalid", "The bundle has no manifest.json.")
    if zf.getinfo(MANIFEST).file_size > s.BUNDLE_MAX_MANIFEST_BYTES:
        raise BundleError(413, "bundle_too_large", "The bundle manifest is too large.")
    try:
        manifest = json.loads(_read_capped(zf, MANIFEST, s.BUNDLE_MAX_MANIFEST_BYTES))
    except (ValueError, UnicodeDecodeError) as exc:
        raise BundleError(422, "bundle_invalid", f"manifest.json is not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BundleError(422, "bundle_invalid", "This is not a Movie Maker project bundle.")
    version = manifest.get("schema_version")
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise BundleError(422, "unsupported_bundle_schema",
                          f"This bundle uses schema_version {version!r}; this Movie Maker reads schema_version "
                          f"{', '.join(map(str, SUPPORTED_SCHEMA_VERSIONS))}. Update Movie Maker to load it.",
                          {"schema_version": version, "supported": list(SUPPORTED_SCHEMA_VERSIONS)})
    tables = manifest.get("tables")
    if not isinstance(tables, dict) or not isinstance(tables.get("projects"), list) or len(tables["projects"]) != 1:
        raise BundleError(422, "bundle_invalid", "The manifest must hold exactly one project.")
    for f in manifest.get("files") or []:
        if not isinstance(f, dict) or f.get("path") not in names or f.get("path") == MANIFEST:
            raise BundleError(422, "bundle_invalid", "The manifest lists a file the bundle does not contain.",
                              {"file": str(f)[:300]})
        if not isinstance(f.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", f["sha256"]):
            raise BundleError(422, "bundle_invalid", "A file in the manifest has no valid sha256.")
    return manifest


def _read_capped(zf: zipfile.ZipFile, name: str, limit: int) -> bytes:
    with zf.open(name) as fh:
        data = fh.read(limit + 1)
    if len(data) > limit:
        raise BundleError(413, "bundle_too_large", f"{name} is larger than allowed.")
    return data


# --------------------------------------------------------------------------- import

def _replace_ids(value, id_map: dict):
    if isinstance(value, str):
        return id_map.get(value, value)
    if isinstance(value, list):
        return [_replace_ids(v, id_map) for v in value]
    if isinstance(value, dict):
        return {id_map.get(k, k): _replace_ids(v, id_map) for k, v in value.items()}
    return value


def import_bundle(session: Session, zip_path: str, user_id: str, title: str | None = None) -> dict:
    """Validate and load a bundle as a new project. Returns {project_id, id_map, warnings, counts}."""
    s = get_settings()
    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as exc:
        raise BundleError(422, "bundle_invalid", "The file is not a zip bundle.") from exc
    with zf:
        manifest = validate_zip(zf, os.path.getsize(zip_path))
        tables_in = manifest["tables"]
        plan = bundled_tables()
        known = {t.name for t, _, _ in plan}
        warnings = [f"Table {name!r} is not part of this Movie Maker; its rows were skipped."
                    for name in tables_in if name not in known and tables_in[name]]

        # Global characters that already exist here are reused, not duplicated.
        from backend.models.character import Character

        reuse_chars = {r["id"] for r in tables_in.get("characters", [])
                       if r.get("project_id") is None and session.get(Character, r["id"]) is not None}
        id_map: dict[str, str] = {}
        for table, _, _ in plan:
            for r in tables_in.get(table.name, []):
                rid = r.get("id")
                if isinstance(rid, str) and rid not in reuse_chars:
                    id_map[rid] = str(uuid.uuid4())
        new_pid = id_map[tables_in["projects"][0]["id"]]
        _remap_input_hashes(tables_in, id_map)

        external = _resolve_external(session, manifest.get("external_refs") or {}, warnings)
        asset_dir = os.path.join(s.STORAGE_BASE_PATH, "assets", new_pid)
        os.makedirs(asset_dir, exist_ok=True)
        file_index = {f["path"]: f for f in manifest.get("files") or []}
        written: list[str] = []
        counts: dict[str, int] = {}
        savepoint = session.begin_nested()  # all or nothing: a bad bundle leaves no rows behind
        try:
            for table, _, _ in plan:
                rows = tables_in.get(table.name, [])
                cols = {c.name: c for c in table.columns}
                out_rows = []
                for r in rows:
                    if table.name == "characters" and r.get("id") in reuse_chars:
                        continue
                    if table.name == "character_loras" and r.get("character_id") in reuse_chars:
                        continue
                    new = {}
                    skip = False
                    for name, col in cols.items():
                        if name not in r:
                            continue
                        v = r[name]
                        target = _fk_target(col)
                        if target == "users":
                            v = user_id if v is not None or not col.nullable else None
                        elif target in EXTERNAL_TABLES and v is not None:
                            v = external[target].get(v)
                            if v is None and not col.nullable:
                                skip = True
                                warnings.append(f"Skipped a {table.name} row: its {target} entry is not "
                                                f"installed here.")
                                break
                        elif target is not None and v is not None and v not in id_map:
                            exists = session.execute(select(Base.metadata.tables[target].c.id)
                                                     .where(Base.metadata.tables[target].c.id == v)).first()
                            if not exists:
                                v = None
                        elif isinstance(col.type, JSON) or isinstance(v, str):
                            v = _replace_ids(v, id_map)
                        new[name] = _decode(v, col.type)
                    if skip:
                        continue
                    for name, col in cols.items():  # a required user column the bundle left out
                        if name not in new and _fk_target(col) == "users" and not col.nullable:
                            new[name] = user_id
                    if table.name == "assets":
                        new["storage_path"] = _write_asset_file(zf, r, new, asset_dir, file_index, warnings,
                                                                written)
                        new["thumbnail_path"] = None
                    if table.name == "projects" and title:
                        new["title"] = title
                    out_rows.append(new)
                if out_rows:
                    session.execute(insert(table), out_rows)
                counts[table.name] = len(out_rows)
            session.flush()
            savepoint.commit()
        except BaseException as exc:
            savepoint.rollback()
            for p in written:
                try:
                    os.remove(p)
                except OSError:
                    pass
            cleanup(asset_dir)
            if isinstance(exc, (DBAPIError, StatementError, ValueError, TypeError)):
                raise BundleError(422, "bundle_invalid", f"The bundle's project data could not be restored: "
                                  f"{type(exc).__name__}.", {"error": str(exc).splitlines()[0][:300]}) from exc
            raise
    return {"project_id": new_pid, "id_map": id_map, "warnings": warnings, "counts": counts,
            "schema_version": manifest["schema_version"], "source_project_id": manifest.get("project_id")}


def _remap_input_hashes(tables_in: dict, id_map: dict) -> None:
    """A shot's input hash covers asset and character ids, which change on import. Re-hash the recorded inputs with
    the new ids so restored shots stay fresh; the old -> new hash goes in id_map, so every copy of it (clip, asset,
    lineage) is rewritten with the ids."""
    from backend.services.incremental_render import input_hash

    for r in tables_in.get("video_clips", []):
        old_inputs, old_hash = r.get("rendered_inputs"), r.get("rendered_input_hash")
        if isinstance(old_inputs, dict) and old_hash and input_hash(old_inputs) == old_hash:
            id_map[old_hash] = input_hash(_replace_ids(old_inputs, id_map))
    for r in tables_in.get("assets", []):
        lineage = r.get("lineage") if isinstance(r.get("lineage"), dict) else {}
        old_inputs, old_hash = lineage.get("shot_inputs"), r.get("input_hash")
        if isinstance(old_inputs, dict) and old_hash and old_hash not in id_map \
                and input_hash(old_inputs) == old_hash:
            id_map[old_hash] = input_hash(_replace_ids(old_inputs, id_map))


def _resolve_external(session: Session, refs: dict, warnings: list) -> dict[str, dict]:
    out: dict[str, dict] = {t: {} for t in EXTERNAL_TABLES}
    for tname, key in _EXTERNAL_KEYS.items():
        t = Base.metadata.tables[tname]
        for old_id, key_value in (refs.get(tname) or {}).items():
            if session.execute(select(t.c.id).where(t.c.id == old_id)).first():
                out[tname][old_id] = old_id
                continue
            match = session.execute(select(t.c.id).where(t.c[key] == key_value)).first() if key_value else None
            out[tname][old_id] = match[0] if match else None
            if not match:
                warnings.append(f"{tname} entry {key_value or old_id!r} is not installed here; references to it "
                                f"were cleared.")
    return out


def _write_asset_file(zf, row: dict, new: dict, asset_dir: str, index: dict, warnings: list, written: list) -> str:
    s = get_settings()
    bundle_path = row.get("bundle_path") or ""
    ext = os.path.splitext(bundle_path)[1] if re.fullmatch(r"assets/[A-Za-z0-9._-]+", bundle_path) else ".bin"
    dest = os.path.join(asset_dir, f"{new['id']}{ext}")
    entry = index.get(bundle_path)
    if entry is None:
        warnings.append(f"Asset {row.get('id')} had no file in the bundle (missing when it was saved).")
        return dest
    real_dir = os.path.realpath(asset_dir)
    if os.path.dirname(os.path.realpath(dest)) != real_dir:  # belt and braces: the name is ours, not the zip's
        raise BundleError(422, "bundle_unsafe_path", "Refused an asset path outside the project folder.")
    h = hashlib.sha256()
    size = 0
    limit = int(entry.get("size") or 0)
    with zf.open(bundle_path) as src, open(dest, "wb") as out:
        written.append(dest)
        for chunk in iter(lambda: src.read(1 << 20), b""):
            size += len(chunk)
            if size > limit or size > s.BUNDLE_MAX_BYTES:
                raise BundleError(422, "bundle_invalid", "A file in the bundle is larger than the manifest says.",
                                  {"file": bundle_path})
            h.update(chunk)
            out.write(chunk)
    if h.hexdigest() != entry["sha256"] or size != limit:
        raise BundleError(422, "bundle_checksum_mismatch", "A file in the bundle is damaged (checksum mismatch).",
                          {"file": bundle_path})
    return dest


def save_upload_to_temp(chunks, max_bytes: int) -> str:
    """Stream an upload to a temp file, refusing it as soon as it passes max_bytes."""
    d = os.path.join(get_settings().STORAGE_BASE_PATH, "bundles", "incoming")
    os.makedirs(d, exist_ok=True)
    fd, path = tempfile.mkstemp(suffix=".zip", dir=d)
    total = 0
    try:
        with os.fdopen(fd, "wb") as out:
            for chunk in chunks:
                total += len(chunk)
                if total > max_bytes:
                    raise BundleError(413, "bundle_too_large", "The bundle is larger than this Movie Maker accepts.",
                                      {"limit": max_bytes})
                out.write(chunk)
    except BaseException:
        os.remove(path)
        raise
    return path


def bundle_dir() -> str:
    d = os.path.join(get_settings().STORAGE_BASE_PATH, "bundles", "out")
    os.makedirs(d, exist_ok=True)
    return d


def safe_filename(title: str) -> str:
    base = re.sub(r"[^A-Za-z0-9._ -]+", "", title or "project").strip().replace(" ", "_")[:80] or "project"
    return f"{base}.aimm.zip"


def cleanup(path: str) -> None:
    try:
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.exists(path):
            os.remove(path)
    except OSError:
        pass
