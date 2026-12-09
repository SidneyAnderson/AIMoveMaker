"""Import Model pipeline body (v1.4 Section A6.2; v1.5 B5, B6). Synchronous: runs in Celery workers.

Stage 1 `run_import` (import_cpu, no GPU, no mutex; QUEUE-04): Civitai, Hugging Face or local intake into staging, header
detection, conversion / quantization into library storage, converted-artifact dedup, then hand-off to the GPU gate.
Stage 2 `run_safety_gate` (gpu_h3, under the GPU mutex): test-load in the H3 runtime plus a short sample render
(IMPORT-10). Only a pass registers the library row and opens disposition (IMPORT-12); a failure leaves the original
untouched and removes the converted artifact (IMPORT-11). Nothing here deletes an original (IMPORT-14, IMPORT-17).
The parent Job carries combined progress on /ws/jobs/{job_id} (QUEUE-04).
"""
import hashlib
import math
import shutil
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.core_video import H3_MAX_USER_LORAS, VRAM_PASS_LINE_GB
from backend.importer import library_dir, staging_dir
from backend.importer.convert import ImportStepError, check_convertible, component_dir_for, quantize_nvfp4
from backend.importer.detect import detect, lora_compatibility_notes
from backend.models.job import Job
from backend.models.lora_registry import LoRARegistry
from backend.models.model_import import ModelImport
from backend.models.model_registry import ModelRegistry

Publish = Callable[[str, int, int, int], None]
GATE_PROMPT = "A short test shot: a red ball rolls across a wooden table in soft daylight, with its sound."
# Weight file names that do not name the model (Diffusers / PEFT defaults); a Hugging Face import uses the repository
# name instead.
GENERIC_WEIGHT_NAMES = frozenset({"pytorch_lora_weights", "diffusion_pytorch_model", "model", "lora", "adapter_model"})


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def _artifact_files(path: Path) -> list[Path]:
    return [path] if path.is_file() else sorted(f for f in path.rglob("*") if f.is_file())


def _set(session: Session, imp: ModelImport, job: Job, status: str, pct: int, publish: Publish | None,
         **job_fields) -> None:
    imp.status = status
    job.progress_pct = pct
    for k, v in job_fields.items():
        setattr(job, k, v)
    session.commit()
    if publish:
        publish(job.id, pct, 0, 100)
    logger.info("Import step", extra={"import_id": imp.id, "status": status})


def _fail(session: Session, imp: ModelImport, job: Job, code: str, message: str, publish: Publish | None) -> None:
    session.rollback()
    imp = session.get(ModelImport, imp.id)
    job = session.get(Job, job.id)
    imp.status, imp.error_code = "failed", code
    imp.gate_log = ((imp.gate_log or "") + f"\n{code}: {message}").strip()[-8000:]
    job.status, job.error_code, job.error_msg = "failed", code, message[:1000]
    job.completed_at = datetime.now(timezone.utc)
    session.commit()
    if publish:
        publish(job.id, job.progress_pct, 0, 100)
    logger.warning("Import failed", extra={"import_id": imp.id, "error_code": code})


# ---------------------------------------------------------------------------------------------------------------
# Stage 1: intake, detection, conversion (import_cpu)
# ---------------------------------------------------------------------------------------------------------------

def _intake_civitai(session: Session, imp: ModelImport, job: Job, publish: Publish | None) -> Path:
    from backend import secrets_store
    from backend.integrations import civitai

    key, _ = secrets_store.resolve("CIVITAI_API_KEY", imp.imported_by)  # value never logged
    ref = civitai.parse_reference(imp.source_url, imp.civitai_id, imp.civitai_version_id)
    meta = civitai.resolve_version(ref, key)
    imp.civitai_id, imp.civitai_version_id = meta["model_id"] or imp.civitai_id, meta["version_id"]
    imp.source_metadata = {**(imp.source_metadata or {}), "civitai": meta}
    session.commit()

    def progress(done, total):
        if total:
            job.progress_pct = min(30, int(30 * done / total))

    path = civitai.download(meta["version_id"], staging_dir() / imp.id, meta.get("file_name"), key, progress,
                            file_id=meta.get("file_id") if ref.file_id else None)
    if meta.get("sha256"):
        got = sha256_file(path)
        if got != meta["sha256"]:
            path.unlink(missing_ok=True)
            raise ImportStepError("conversion_failed", f"The download's SHA-256 {got[:12]} does not match Civitai's "
                                                       f"{meta['sha256'][:12]} for {meta.get('file_name')}.")
    imp.local_path = str(path)
    session.commit()
    return path


def _intake_huggingface(session: Session, imp: ModelImport, job: Job, publish: Publish | None) -> Path:
    """Resolve the reference against the repository's full file list, check free space, then download into staging.
    The card (Markdown) feeds the description; base model and trigger words feed the LoRA row."""
    from backend import secrets_store
    from backend.integrations import huggingface as hf
    from backend.services.job_progress import report_stage

    token, _ = secrets_store.resolve("HF_TOKEN", imp.imported_by)  # value never logged
    opts = imp.options or {}
    report_stage("Hugging Face: reading the repository", pct=3)
    ref = hf.parse_reference(imp.source_url, opts.get("hf_filename"), opts.get("hf_revision"))
    try:
        meta = hf.resolve(ref, token)
    except hf.HuggingFaceError as exc:
        raise ImportStepError(exc.error_code, exc.message) from None
    imp.source_metadata = {**(imp.source_metadata or {}), "huggingface": meta}
    session.commit()
    dest = staging_dir() / imp.id
    dest.mkdir(parents=True, exist_ok=True)
    need = int(meta["total_bytes"] * 1.05) + (1 << 26)
    free = shutil.disk_usage(dest).free
    if free < need:  # A14.2: fail early on disk space, before any byte is fetched
        raise ImportStepError("insufficient_storage", f"The download needs about {need / 1e9:.1f} GB in staging; "
                                                      f"{free / 1e9:.1f} GB is free.")
    label = f"Hugging Face: downloading {meta['path']}"
    report_stage(label, pct=5)
    last = {"pct": -1}

    def progress(done, total):
        if total:
            pct = 5 + min(25, int(25 * done / total))
            if pct != last["pct"]:
                last["pct"] = pct
                report_stage(f"{label} ({done / 1e9:.2f} of {total / 1e9:.2f} GB)", pct=pct)

    try:
        path = hf.download(meta, dest, token, progress)
    except hf.HuggingFaceError as exc:
        raise ImportStepError(exc.error_code, exc.message) from None
    imp.local_path = str(path)
    session.commit()
    report_stage("Download complete; reading the file", pct=31)
    return path


def run_import(session: Session, import_id: str, publish: Publish | None = None,
               dispatch: Callable[[str], None] | None = None) -> str:
    """Stage 1. Returns the import status reached. `dispatch(import_id)` queues the GPU safety gate."""
    imp = session.get(ModelImport, import_id)
    job = session.get(Job, imp.job_id)
    job.status, job.started_at = "running", datetime.now(timezone.utc)
    work = staging_dir() / imp.id
    artifact: Path | None = None
    try:
        _set(session, imp, job, "detecting", 2, publish)
        if imp.source == "civitai":
            src = _intake_civitai(session, imp, job, publish)
        elif imp.source == "huggingface":
            src = _intake_huggingface(session, imp, job, publish)
        else:
            src = Path(imp.local_path)
        if not src.exists():
            raise ImportStepError("conversion_failed", "The intake file is not there any more.")

        det = detect(str(src))
        imp.detected_layout = det["layout"] if det["layout"] in (
            "standard_diffusers", "comfyui_packed", "comfyui_quant", "lora") else "unknown"
        imp.source_metadata = {**(imp.source_metadata or {}), "header": det, "file_name": src.name}
        session.commit()
        opts = imp.options or {}

        if det["layout"] == "lora":
            lora = det["lora"]
            meta0 = imp.source_metadata or {}
            civ_base = ((meta0.get("civitai") or {}).get("base_model")
                        or (meta0.get("huggingface") or {}).get("base_model") or "")
            family = opts.get("core_video_model") or lora["family_hint"] or (
                "minimax_h3" if "h3" in civ_base.lower() and "image" not in civ_base.lower() else None)
            if family != "minimax_h3":
                raise ImportStepError("lora_architecture_mismatch",
                                      "Only MiniMax H3 video LoRAs can be imported (v1.5); this one does not match.")
            _set(session, imp, job, "converting", 40, publish)
            dest = library_dir() / "loras" / imp.id
            dest.mkdir(parents=True, exist_ok=True)
            artifact = dest / f"{src.stem}.diffusers.safetensors"
            # Every source layout (musubi `lora_unet_`, ComfyUI, `diffusion_model.`, Diffusers) is written out with
            # Diffusers names; ComfyUI-quantized tensors are dequantized first. The original stays where it was.
            from backend.importer.comfy_quant import convert_lora

            prov = convert_lora(str(src), str(artifact), qkv_order=opts.get("qkv_order") or "concat")
            imp.source_metadata = {**imp.source_metadata, "provenance": {**prov, "original_path": str(src),
                                                                         "original_file": src.name}}
        else:
            check_convertible(det)
            if det.get("role") != "generator":
                raise ImportStepError("conversion_failed",
                                      "Only H3 transformer checkpoints are imported; companions come with the H3 pack.")
            if imp.target_quant != "nvfp4":
                raise ImportStepError("quantization_failed",
                                      "H3 checkpoints are imported as NVFP4 (the only format measured to fit 32 GB).")
            if det["layout"] in ("comfyui_quant", "comfyui_packed"):
                from backend.importer.comfy_quant import convert_checkpoint

                partition = opts.get("h3_partition") or "fl2va"
                sub = "transformer_ref" if partition == "ref2va" else "transformer"
                _set(session, imp, job, "converting", 20, publish)
                comp = work / "diffusers" / sub
                cfg = Path(get_settings().H3_MODEL_DIR or "") / sub / "config.json"
                prov = convert_checkpoint(str(src), comp, cfg, qkv_order=opts.get("qkv_order") or "concat")
                imp.source_metadata = {**imp.source_metadata, "provenance": {**prov, "original_path": str(src),
                                                                             "original_file": src.name}}
                session.commit()
                det = {**det, "layout": "standard_diffusers", "is_dir": True, "component": sub, "quant_format": None}
                src = comp
            if det.get("quant_format") == "nvfp4":
                _set(session, imp, job, "converting", 40, publish)
                dest = library_dir() / "models" / imp.id
                shutil.copytree(src, dest, dirs_exist_ok=True)
                artifact = dest
            else:
                partition = opts.get("h3_partition") or ("ref2va" if det.get("component") == "transformer_ref"
                                                          else "fl2va")
                _set(session, imp, job, "quantizing", 35, publish)
                model_dir, sub = component_dir_for(str(src), det, partition, work)
                out = library_dir() / "models" / imp.id
                manifest = quantize_nvfp4(model_dir, sub, out)
                imp.source_metadata = {**imp.source_metadata, "quantize": {
                    k: manifest.get(k) for k in ("recipe", "bf16_gb", "nvfp4_gb", "seconds_total", "modelopt")}}
                artifact = out
                shutil.rmtree(work / "diffusers", ignore_errors=True)  # BF16 intermediate; the original is kept

        digest = sha256_file(_artifact_files(artifact)[0] if artifact.is_dir() else artifact)
        imp.source_metadata = {**imp.source_metadata, "artifact_sha256": digest}
        cls = LoRARegistry if det["layout"] == "lora" else ModelRegistry
        dup = session.execute(select(cls).where(cls.sha256_hash == digest, cls.is_active == True)).scalars().first()  # noqa: E712
        if dup is not None:
            raise ImportStepError("duplicate_model", f"Already in the library as {dup.name}.")
        imp.artifact_path = str(artifact)
        _set(session, imp, job, "safety_gate", 60, publish)
        if dispatch:
            dispatch(imp.id)
        return imp.status
    except ImportStepError as exc:
        _cleanup_artifact(artifact)
        _fail(session, imp, job, exc.error_code, exc.message, publish)
        return "failed"
    except Exception as exc:  # noqa: BLE001
        _cleanup_artifact(artifact)
        code = getattr(exc, "error_code", None) or "conversion_failed"
        _fail(session, imp, job, code, getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"[:500],
              publish)
        logger.debug(traceback.format_exc())
        return "failed"


def _cleanup_artifact(artifact: Path | None) -> None:
    """Remove a converted artifact from library storage. Never touches the original (IMPORT-11, IMPORT-14)."""
    if artifact is None:
        return
    lib = library_dir().resolve()
    target = artifact.resolve()
    if lib not in target.parents:
        return  # not ours
    victim = target if target.is_dir() else target.parent
    shutil.rmtree(victim, ignore_errors=True)


# ---------------------------------------------------------------------------------------------------------------
# Stage 2: safety gate (gpu_h3, under the GPU mutex)
# ---------------------------------------------------------------------------------------------------------------

def _registry_path(session: Session, machine_key: str) -> str:
    row = session.execute(select(ModelRegistry).where(ModelRegistry.machine_key == machine_key)).scalar_one_or_none()
    if row is None or not row.is_active or not row.storage_path:
        raise ImportStepError("missing_model_piece", f"The H3 pack piece {machine_key} is not registered and active.")
    return row.storage_path


def _reference_image(width: int, height: int):
    from PIL import Image

    img = Image.new("RGB", (width, height))
    px = img.load()
    for y in range(height):
        for x in range(width):
            px[x, y] = (int(255 * x / width), int(160 * y / height), 90)
    return img


def check_render(out, frames: int) -> list[str]:
    """Pass criteria for the gate: expected frames, finite pixels, audio present and finite, VRAM under the line."""
    problems = []
    seq = list(out.frames) if out.frames is not None else []
    if len(seq) != frames:
        problems.append(f"expected {frames} frames, got {len(seq)}")
    try:
        import numpy as np

        arr = np.asarray(seq, dtype="float32")
        if arr.size == 0 or not np.isfinite(arr).all():
            problems.append("video has non-finite values")
        elif float(arr.std()) < 1e-4:
            problems.append("video is a flat image")
    except Exception as exc:  # noqa: BLE001
        problems.append(f"video unreadable: {exc}")
    if out.audio is None:
        problems.append("no audio track")
    else:
        try:
            a = out.audio.float()
            if not bool(a.isfinite().all()):
                problems.append("audio has non-finite values")
        except Exception:  # noqa: BLE001
            pass
    if not out.peak_reserved_gb or out.peak_reserved_gb >= VRAM_PASS_LINE_GB or math.isnan(out.peak_reserved_gb):
        problems.append(f"peak VRAM {out.peak_reserved_gb} GB is not under {VRAM_PASS_LINE_GB} GB")
    return problems


def run_safety_gate(session: Session, import_id: str, publish: Publish | None = None,
                    runtime_factory: Callable | None = None) -> bool:
    """Stage 2. Caller holds the GPU mutex. `runtime_factory(ckpts)` defaults to the real H3Runtime."""
    from backend.engines.h3_runtime import H3Checkpoints

    s = get_settings()
    imp = session.get(ModelImport, import_id)
    job = session.get(Job, imp.job_id)
    artifact = Path(imp.artifact_path or "")
    det = (imp.source_metadata or {}).get("header") or {}
    is_lora = imp.detected_layout == "lora"
    log: list[str] = []
    try:
        _set(session, imp, job, "safety_gate", 65, publish)
        te = _registry_path(session, "minimax_h3_text_encoder")
        if is_lora:
            partition = "ref2va" if (det.get("lora") or {}).get("partition_hint") == "ref2va" else "fl2va"
            base = _registry_path(session, f"minimax_h3_turbo4_{partition}")
            ckpt = H3Checkpoints(s.H3_MODEL_DIR, te, base, partition)
        else:
            partition = (imp.options or {}).get("h3_partition") or (
                "ref2va" if det.get("component") == "transformer_ref" else "fl2va")
            pth = artifact / "modelopt_nvfp4.pth" if artifact.is_dir() else artifact
            ckpt = H3Checkpoints(s.H3_MODEL_DIR, te, str(pth), partition)
        if runtime_factory is None:
            from backend.engines.h3_runtime import H3Runtime as runtime_factory  # noqa: N813
        # Live progress (no-ops unless the Celery task made a job reporter current): the gate used to sit on one
        # label for minutes (December 8, 2026: 21 s test load plus a 243 s render with no visible progress).
        from backend.services.job_progress import report_phase, report_stage

        report_stage("Safety gate: test load", pct=66)
        rt = runtime_factory(ckpt)
        load_s = rt.load()
        log.append(f"test-load ok in {load_s:.0f} s ({partition})")
        # The render's denoise steps report through the H3 runtime's step hook into 70 to 95 percent.
        report_phase("Safety gate: test render", base=70, span=25)
        if is_lora:
            layers = rt.set_loras([(str(artifact), 1.0)])
            if layers:  # v1.6 C16: the real runtime attaches when render() loads the transformer
                log.append(f"LoRA attached to {sum(layers.values())} layers")
        frames, w, h = s.IMPORT_GATE_FRAMES, 1024, 576
        refs = None
        if partition == "ref2va":
            from diffusers.modular_pipelines.minimax_h3 import MiniMaxH3ImageReference

            refs = [MiniMaxH3ImageReference(image=_reference_image(w, h))]
        prompt = ("<Picture 1> " if refs else "") + GATE_PROMPT
        out = rt.render(prompt, frames=frames, width=w, height=h, steps=s.IMPORT_GATE_STEPS, references=refs)
        log.append(f"render {out.seconds:.0f} s, peak reserved {out.peak_reserved_gb} GB")
        report_stage("Safety gate: checking the render", pct=96)
        if is_lora and not layers and getattr(rt, "lora_layers", None):
            log.append(f"LoRA attached to {sum(rt.lora_layers.values())} layers")
        sample = Path(s.STORAGE_BASE_PATH) / "imports" / imp.id / "gate_sample.mp4"
        try:
            rt.save_mp4(out, str(sample))
            log.append(f"sample saved ({sample.name})")
        except Exception as exc:  # noqa: BLE001
            log.append(f"sample not saved: {type(exc).__name__}")
        problems = check_render(out, frames)
        rt.unload()
        if problems:
            raise ImportStepError("safety_gate_failed", "; ".join(problems))
        imp.gate_passed = True
        imp.gate_log = "\n".join(log)
        imp.source_metadata = {**(imp.source_metadata or {}), "gate": {
            "peak_reserved_gb": out.peak_reserved_gb, "render_s": round(out.seconds, 1), "load_s": round(load_s, 1),
            "frames": frames, "sample": str(sample)}}
        _register(session, imp, out.peak_reserved_gb, load_s)
        imp.status = "awaiting_disposition"
        job.status, job.progress_pct, job.completed_at = "done", 100, datetime.now(timezone.utc)
        session.commit()
        if publish:
            publish(job.id, 100, 100, 100)
        return True
    except Exception as exc:  # noqa: BLE001
        imp.gate_log = "\n".join(log)
        session.commit()
        _cleanup_artifact(artifact if imp.artifact_path else None)
        code = getattr(exc, "error_code", None) or "safety_gate_failed"
        if code not in ("missing_model_piece",):
            code = "safety_gate_failed"
        _fail(session, imp, job, code, getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"[:500],
              publish)
        return False


def _rate_and_preview(row: LoRARegistry, civ: dict, source_url: str | None = None) -> None:
    """Content rating and preview image for an imported LoRA (owner request December 8, 2026): the Civitai model card's
    NSFW flag first, then the source domain (civitai.red -> NSFW, civitai.com -> SFW). When neither decides (a local
    file, or no card flag) the LoRA is unrated and the app asks the user; it is shown as NSFW until then. Best effort:
    a Civitai or network problem never fails the import."""
    from backend.services import lora_media_service

    try:
        if civ and "images" in civ:
            lora_media_service.apply_civitai_meta(row, civ, source_url=source_url)
        else:
            lora_media_service._apply_domain_or_unrated(row, source_url)
    except Exception as exc:  # noqa: BLE001
        logger.warning("LoRA rating / preview from Civitai skipped", extra={"error": type(exc).__name__})
        try:
            lora_media_service.mark_unrated(row)
        except Exception:  # noqa: BLE001
            pass


def _register(session: Session, imp: ModelImport, peak_gb: float, load_s: float) -> None:
    """IMPORT-15/16: library row with layout, quant, notes, visibility, owner and the converted artifact's hash."""
    from backend.h3_registry import H3_COMPANIONS, minimax_license_status

    opts = imp.options or {}
    meta = imp.source_metadata or {}
    civ = meta.get("civitai") or {}
    hf = meta.get("huggingface") or {}
    det = meta.get("header") or {}
    stem = Path(meta.get("file_name") or imp.id).stem
    if hf and (hf.get("kind") == "folder" or stem in GENERIC_WEIGHT_NAMES):
        stem = hf["repo_id"].split("/")[-1]  # "pytorch_lora_weights" says nothing; the repository name does
    name = opts.get("name") or (civ.get("model_name") or stem)
    display = opts.get("display_name") or name
    visibility = opts.get("visibility") or "user"
    prov = meta.get("provenance") or {}
    prov_note = None
    if prov:
        prov_note = (f"Converted from {prov.get('source_format')} ({', '.join(prov.get('conversion') or []) or 'no change'}"
                     f"); {'LOSSY' if prov.get('lossy') else 'lossless'}: {prov.get('lossy_note')} Original kept: "
                     f"{prov.get('original_file')}")
        opts = {**opts, "lora_compatibility_notes": "; ".join(
            n for n in (opts.get("lora_compatibility_notes"), prov_note) if n)}
    from backend.descriptions import build_import_description

    kind = "lora" if imp.detected_layout == "lora" else "model"
    common = dict(display_name=display, storage_path=imp.artifact_path, source_url=imp.source_url,
                  civitai_id=imp.civitai_id, sha256_hash=meta.get("artifact_sha256"), added_by=imp.imported_by,
                  visibility=visibility, owner_id=imp.imported_by, core_video_model="minimax_h3",
                  lora_compatibility_notes=opts.get("lora_compatibility_notes"), original_disposition="pending",
                  # IMPORT description: author text (Civitai HTML or HF card) summarised, plus type and base model.
                  # The user may pass their own in the import options; they can edit it later in the library.
                  description=opts.get("description") or build_import_description(
                      kind=kind,
                      base_model=civ.get("base_model") or ("MiniMax-H3" if kind == "model" else "MiniMax H3"),
                      source_metadata=meta, display_name=display))
    if imp.detected_layout == "lora":
        lora = det.get("lora") or {}
        notes = "; ".join(n for n in (common.pop("lora_compatibility_notes"), lora_compatibility_notes(lora)) if n)
        row = LoRARegistry(name=f"{name}-{imp.id[:8]}", architecture="minimax_h3",
                           base_model=civ.get("base_model") or "MiniMax H3",
                           target_partition=lora.get("partition_hint", "both"), key_layout=lora.get("key_layout"),
                           converted=bool(prov.get("conversion")),
                           trigger_words=civ.get("trained_words") or hf.get("trained_words") or [],
                           lora_compatibility_notes=notes, **common)
        row.civitai_version_id = imp.civitai_version_id
        session.add(row)
        session.flush()
        imp.lora_id = row.id
        _rate_and_preview(row, civ, imp.source_url)
    else:
        partition = opts.get("h3_partition") or ("ref2va" if det.get("component") == "transformer_ref" else "fl2va")
        mb = int(round(peak_gb * 1024))
        row = ModelRegistry(name=f"{name}-{imp.id[:8]}", type="video", architecture="minimax_h3",
                            vram_floor_mb=mb, vram_recommended_mb=mb, max_lora_stack_size=H3_MAX_USER_LORAS,
                            base_model="MiniMax-H3", role="generator", layout="standard_diffusers",
                            quant_format="nvfp4", companion_requirements=list(H3_COMPANIONS),
                            source_layout=imp.detected_layout, source_sha256=None, import_job_id=imp.job_id,
                            h3_partition=partition, fits_target_vram=peak_gb < VRAM_PASS_LINE_GB,
                            peak_vram_gb=peak_gb, load_time_sec=round(load_s, 1),
                            license_spdx_or_name="MiniMax-H3 Community License",
                            license_authorization_status=minimax_license_status(), **common)
        session.add(row)
        session.flush()
        imp.model_id = row.id
