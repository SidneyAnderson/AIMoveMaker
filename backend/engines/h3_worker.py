"""H3 worker: executes a planned route for the five core operations (Phase 3; v1.5 Sections B4 to B6).

The adapter's plan() picks the route (native Ref2VA or the FL2VA / ffmpeg fallback); this module runs it on the
gpu_h3 worker with the measured H3 runtime (h3_runtime.H3Runtime) and the ffmpeg helpers (media.py).

| Operation | Native route (gate h3_ref2va pass) | Fallback route |
|---|---|---|
| generate_shot | FL2VA t2va (text) or fl2va (first / last keyframe) | none needed |
| continue_shot | Ref2VA, the source's last frames as <Video 1> | FL2VA from the last frame, first frame dropped |
| edit_shot | Ref2VA, the in/out span as <Video 1>, rendered span spliced back | FL2VA between the span's end frames, spliced |
| keep_consistent | Ref2VA with the ordered reference images (and the source shot) | FL2VA, first reference as first frame |
| restore_refine | fallback only: RIFE (if asked) then ffmpeg lanczos upscale | same |

Seed Hunter (v1.4 A9): `options.previews` renders Stage-1 takes for seeds a, a+1000, a+2000 (PREVIEW-01) at the
preview size the API sets; the API promotes one. Stage-2 (`options.stage2`) is the labeled spatial fallback while the
H3 3D latent upscaler is not ported (PREVIEW-05, PREVIEW-08) and exports first and last frame stills (PREVIEW-06).
Forced audio (GEN-H3-06): `mux_only` muxes the asset onto the render; `latent_lock` conditions a Ref2VA render on it
as <Audio 1> and then muxes the original on as well.
A warm worker keeps the last loaded partition between shots (B5-06) and swaps partitions under the GPU mutex (B4-02).
Caller holds the GPU mutex. torch / diffusers are imported lazily so the API venv can import this module.
"""
import math
import random
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.core_video import H3_DEFAULT_BASE_VARIANT, H3_MAX_USER_LORAS, H3_VARIANT_DEFAULT_STEPS
from backend.engines import media
from backend.engines.h3_runtime import H3Checkpoints
from backend.pipelines.adapters.base import (
    CoreOperation, RenderedFile, RouteResult, RouteTrace, RoutingError, ShotRequest,
)

FPS = 24
MIN_FRAMES, MAX_FRAMES = 124, 345          # v1.5 B3-03, measured 2026-12-02
DEFAULT_SIZE = (1344, 768)                # trained 16:9 canvas (v1.6 C6). VRAM at this size is unmeasured.
MAX_REFS = {"image": 9, "video": 3, "audio": 3}   # diffusers MiniMaxH3*Reference limits
_LABEL = {"image": "Picture", "video": "Video", "audio": "Audio"}

Progress = Callable[[int, str], None]


def legal_frames(frames: int | None) -> int:
    """Snap to the 17n+5 series inside 124 to 345 (None means the shortest clip)."""
    if not frames:
        return MIN_FRAMES
    n = math.ceil((max(MIN_FRAMES, min(MAX_FRAMES, frames)) - 5) / 17)
    return min(MAX_FRAMES, 17 * n + 5)


def frames_to_cover(seconds: float) -> int:
    """Shortest legal render that covers a span (edit_shot renders at least 124 frames, then trims)."""
    return legal_frames(math.ceil(seconds * FPS))


# GEN-H3-06 latent_lock. MiniMax's reference prompt guide: an <Audio N> can be "fully copied" as the target's
# complete final soundtrack; its model card limits a reference clip to 2 to 15 seconds.
AUDIO_LOCK_PROMPT = ("<Picture 1> <Audio 1> Use <Audio 1> as the complete final soundtrack of this shot, reused one "
                     "to one (fully copy). Time the action, gestures and any lip movement to it.")
AUDIO_LOCK_MIN_S, AUDIO_LOCK_MAX_S = 2.0, 15.0


def label_prompt(prompt: str, kinds: list[str]) -> str:
    """Prefix the reference labels the prompt does not already name (<Picture i>, <Video k>, <Audio j>)."""
    counts: dict[str, int] = {}
    labels = []
    for kind in kinds:
        counts[kind] = counts.get(kind, 0) + 1
        labels.append(f"<{_LABEL[kind]} {counts[kind]}>")
    missing = [label for label in labels if label not in (prompt or "")]
    return " ".join([*missing, (prompt or "").strip()]).strip()


def check_reference_counts(kinds: list[str]) -> None:
    for kind, limit in MAX_REFS.items():
        if kinds.count(kind) > limit:
            raise RoutingError("profile_limit_violation", f"H3 takes at most {limit} {kind} references.",
                               {"limit": f"{kind}_references", "max": limit, "value": kinds.count(kind)})
    if "audio" in kinds and not any(k in kinds for k in ("image", "video")):
        raise RoutingError("source_asset_required", "A voice reference needs an image or video reference with it.")


# --- warm runtime cache (B5-06) ---------------------------------------------------------------------------------
_WARM: dict[str, Any] = {"key": None, "rt": None}


def unload_warm() -> float | None:
    """Release the warm runtime. Returns the GB torch still holds afterwards (None when nothing was loaded)."""
    rt = _WARM.get("rt")
    _WARM.update(key=None, rt=None)
    return rt.unload() if rt is not None else None


@dataclass
class RunContext:
    session: Session                       # sync session (Celery side)
    job_id: str
    project_id: str
    out_dir: str
    progress: Progress | None = None
    runtime_factory: Callable | None = None   # tests pass a fake; default H3Runtime
    upscale_runner: Callable | None = None    # tests pass a fake LightX2V runner
    notes: list = field(default_factory=list)


class H3Worker:
    def __init__(self, ctx: RunContext):
        self.ctx = ctx
        self.s = get_settings()
        self.metrics: dict = {"renders": []}
        Path(ctx.out_dir).mkdir(parents=True, exist_ok=True)

    # --- lookups --------------------------------------------------------------------------------------------------
    def _registry_path(self, machine_key: str) -> str:
        from backend.models.model_registry import ModelRegistry

        row = self.ctx.session.execute(
            select(ModelRegistry).where(ModelRegistry.machine_key == machine_key)).scalar_one_or_none()
        if row is None or not row.is_active or not row.storage_path:
            raise RoutingError("missing_model_piece", f"The H3 pack piece {machine_key} is not registered and active.",
                               {"machine_key": machine_key})
        return row.storage_path

    def checkpoints(self, variant: str, partition: str) -> H3Checkpoints:
        return H3Checkpoints(self.s.H3_MODEL_DIR, self._registry_path("minimax_h3_text_encoder"),
                             self._registry_path(f"minimax_h3_{variant}_{partition}"), partition)

    def asset_path(self, asset_id: str | None) -> str | None:
        if not asset_id:
            return None
        from backend.models.asset import Asset

        asset = self.ctx.session.get(Asset, asset_id)
        if asset is None or asset.project_id != self.ctx.project_id or not Path(asset.storage_path).exists():
            raise RoutingError("source_asset_required", "A source or reference asset is missing from this project.",
                               {"asset_id": asset_id})
        return asset.storage_path

    def loras(self, request: ShotRequest) -> list[tuple[str, float]]:
        from backend.models.lora_registry import LoRARegistry

        out, skipped = [], []
        for entry in list(request.lora_stack or []):
            row = self.ctx.session.get(LoRARegistry, (entry or {}).get("lora_id"))
            if row is None or row.core_video_model != "minimax_h3" or not Path(row.storage_path).exists():
                raise RoutingError("lora_architecture_mismatch", "A LoRA in the stack is not an available H3 LoRA.",
                                   {"lora_id": (entry or {}).get("lora_id")})
            # Note N4-01: video renders run stage12 LoRAs; upscale LoRAs only with an explicit override (LORA-03);
            # vocal LoRAs only in dialogue takes.
            slot = entry.get("slot") or row.default_slot or "stage12"
            slot = "stage12" if slot == "general" else slot
            if slot == "vocal" or (slot == "upscale" and not entry.get("override")):
                skipped.append({"lora_id": row.id, "slot": slot})
                continue
            scale = entry.get("strength", entry.get("scale", entry.get("weight", 1.0)))
            out.append((row.storage_path, float(scale)))
        if skipped:
            self.metrics["loras_not_applied"] = skipped
        if len(out) > H3_MAX_USER_LORAS:
            raise RoutingError("profile_limit_violation", f"At most {H3_MAX_USER_LORAS} LoRAs on an H3 shot.",
                               {"limit": "lora_stack", "max": H3_MAX_USER_LORAS, "value": len(out)})
        return out

    def _progress(self, pct: int, note: str) -> None:
        if self.ctx.progress:
            self.ctx.progress(pct, note)

    def _out(self, stem: str) -> str:
        return str(Path(self.ctx.out_dir) / f"{stem}_{uuid.uuid4().hex[:8]}.mp4")

    # --- runtime ------------------------------------------------------------------------------------------------
    def runtime(self, ckpts: H3Checkpoints):
        key = (ckpts.model_dir, ckpts.text_encoder_ckpt, ckpts.transformer_ckpt, ckpts.partition)
        if self.s.H3_WARM_WORKER and _WARM["key"] == key and self.ctx.runtime_factory is None:
            self.metrics["warm"] = True
            self._progress(3, f"H3 {ckpts.partition} ready (warm)")
            return _WARM["rt"]
        left = unload_warm()  # B4-02: one partition on the card at a time
        try:  # image jobs share this worker (v1.6 test run): drop a warm image pipeline before H3 loads
            from backend.pipelines.image import get_image_pipeline

            get_image_pipeline().unload()
        except Exception:  # noqa: BLE001
            pass
        if left is not None:
            self.metrics["swap_left_gb"] = left
        factory = self.ctx.runtime_factory
        if factory is None:
            from backend.engines.h3_runtime import H3Runtime as factory  # noqa: N813
        rt = factory(ckpts)
        self._progress(3, f"loading H3 {ckpts.partition}")
        try:
            self.metrics["load_s"] = round(rt.load(), 1)
        except BaseException:  # also a cancel (JobCancelled) during the load
            rt.unload()  # a failed load must not leave half a model on the card
            raise
        self.metrics["warm"] = False
        if self.s.H3_WARM_WORKER and self.ctx.runtime_factory is None:
            _WARM.update(key=key, rt=rt)
        return rt

    def _render(self, trace: RouteTrace, request: ShotRequest, prompt: str, *, frames: int, seed: int,
                first=None, last=None, refs=None, stem: str = "shot") -> tuple[str, Any]:
        rt = self.runtime(self.checkpoints(trace.base_variant, trace.partition))
        rt.set_loras(self.loras(request))
        width, height = request.width or DEFAULT_SIZE[0], request.height or DEFAULT_SIZE[1]
        steps = request.steps or trace.steps or H3_VARIANT_DEFAULT_STEPS[trace.base_variant or H3_DEFAULT_BASE_VARIANT]
        try:
            out = rt.render(prompt, frames=frames, width=width, height=height, steps=steps, seed=seed,
                            first_frame=first, last_frame=last, references=refs)
        except BaseException:  # also a cancel (JobCancelled), which can stop it between a block's load and offload
            if _WARM["rt"] is rt:
                unload_warm()  # do not keep a runtime whose render failed (it may hold stale buffers)
            else:
                rt.unload()
            raise
        path = rt.save_mp4(out, self._out(stem), fps=FPS)
        self.metrics["renders"].append({"seed": seed, "frames": frames, "steps": steps, "width": width,
                                        "height": height, "peak_reserved_gb": out.peak_reserved_gb,
                                        "render_s": round(out.seconds, 1), "audio": out.audio is not None})
        self.metrics["peak_reserved_gb"] = max(self.metrics.get("peak_reserved_gb", 0), out.peak_reserved_gb)
        if not self.s.H3_WARM_WORKER or self.ctx.runtime_factory is not None:
            rt.unload()
            if _WARM["rt"] is rt:
                _WARM.update(key=None, rt=None)
        return path, out

    # --- references ---------------------------------------------------------------------------------------------
    @staticmethod
    def _image(path: str):
        from PIL import Image

        return Image.open(path).convert("RGB")

    def _refs(self, items: list[tuple[str, str]]) -> tuple[list, list[str]]:
        """items: (kind, path). Returns diffusers references and their kinds, in order."""
        kinds = [k for k, _ in items]
        check_reference_counts(kinds)
        from diffusers.modular_pipelines.minimax_h3 import (
            MiniMaxH3AudioReference, MiniMaxH3ImageReference, MiniMaxH3VideoReference,
        )
        cls = {"image": MiniMaxH3ImageReference, "video": MiniMaxH3VideoReference, "audio": MiniMaxH3AudioReference}
        return [cls[k].from_file(p) for k, p in items], kinds

    def _voice(self, request: ShotRequest) -> list[tuple[str, str]]:
        path = self.asset_path(request.options.get("voice_reference_asset_id"))
        return [("audio", path)] if path else []

    def _seed(self, request: ShotRequest) -> int:
        return request.seed if request.seed is not None and request.seed >= 0 else random.randint(0, 2**31 - 1)

    # --- operations ---------------------------------------------------------------------------------------------
    def execute(self, operation: CoreOperation, request: ShotRequest, trace: RouteTrace) -> RouteResult:
        t0 = time.time()
        handler = {
            CoreOperation.generate_shot: self._generate,
            CoreOperation.continue_shot: self._continue,
            CoreOperation.edit_shot: self._edit,
            CoreOperation.keep_consistent: self._consistent,
            CoreOperation.restore_refine: self._restore,
        }[operation]
        files = handler(request, trace)
        self.metrics["total_s"] = round(time.time() - t0, 1)
        if self.ctx.notes:
            self.metrics["notes"] = list(self.ctx.notes)
        for f in files:
            try:
                if f.kind == "image":
                    from PIL import Image

                    f.width, f.height = Image.open(f.path).size
                    continue
                p = media.probe(f.path)
                f.width, f.height, f.duration_ms = p.width, p.height, int(p.duration_s * 1000)
            except (media.MediaError, OSError):
                pass
        return RouteResult(trace=trace, files=files, metrics=self.metrics)

    def _seeds(self, request: ShotRequest) -> list[int]:
        """PREVIEW-01: Stage-1 takes use a, a+1000, a+2000; a single render uses a."""
        count = max(1, min(int(request.options.get("previews") or 1), 3))
        first = self._seed(request)
        return [first + 1000 * i for i in range(count)]

    def _many(self, request: ShotRequest, render_one: Callable[[int], str], subtype: str = "clip"
              ) -> list[RenderedFile]:
        """Seed Hunter: N seeds become previews; a single seed is the output."""
        seeds = self._seeds(request)
        previews = bool(request.options.get("previews"))
        files = []
        from backend.services.job_progress import current_reporter

        rep = current_reporter()
        for i, seed in enumerate(seeds):
            take = f"take {i + 1} of {len(seeds)}: " if len(seeds) > 1 else ""
            steps = int(request.steps or 0)
            if rep is not None and steps:
                # The denoise steps of all takes share one counter (take 2 of 3, step 5 of 12).
                rep.phase(f"{take}preparing", base=10 + 80 * i / len(seeds), span=80 / len(seeds), units=steps,
                          unit_offset=i * steps, total_units=len(seeds) * steps)
            if not (rep is not None and steps):
                self._progress(10 + int(80 * i / len(seeds)), f"{take}preparing" if take else "preparing")
            path = self._force_audio(request, render_one(seed))
            if rep is not None:
                rep.stage_update(f"{take}saving", pct=10 + int(80 * (i + 1) / len(seeds)) - 1, reset_steps=False)
            files.append(RenderedFile(path=path, role="preview" if previews else "output", seed=seed,
                                      subtype="preview" if previews else subtype))
        return files

    def _force_audio(self, request: ShotRequest, path: str) -> str:
        """GEN-H3-06: the forced audio becomes the shot's soundtrack. mux_only puts it on the render; latent_lock
        has already conditioned the render on it (h3.ref2va.audio_lock) and then puts the original file on too, so
        the sound is bit-exact. mux_only, and a latent_lock that could not run as Ref2VA, are labelled mux fallbacks."""
        mode = request.options.get("force_audio_mode") or "off"
        if mode == "off" or not request.options.get("force_audio_asset_id"):
            return path
        audio = self.asset_path(request.options["force_audio_asset_id"])
        locked = bool(self.metrics.get("audio_locked"))
        self.metrics["force_audio"] = {"mode": mode, "fallback": None if locked else "mux_only", "conditioned": locked}
        return media.mux_audio(path, audio, self._out("forced_audio"))

    def _audio_lock(self, request: ShotRequest, trace: RouteTrace) -> list[RenderedFile]:
        """GEN-H3-06 latent_lock: Ref2VA with <Picture 1> (first frame or first reference) and the forced audio as
        <Audio 1>, asked to reuse it as the whole soundtrack (MiniMax's prompt guide: fully copy)."""
        picture = self.asset_path(request.first_frame_asset_id or request.reference_asset_ids[0])
        audio = self.asset_path(request.options["force_audio_asset_id"])
        try:
            seconds = media.audio_duration(audio)
        except (media.MediaError, ValueError):
            seconds = 0.0
        if not AUDIO_LOCK_MIN_S <= seconds <= AUDIO_LOCK_MAX_S:
            raise RoutingError("profile_limit_violation",
                               f"Audio lock takes a clip of {AUDIO_LOCK_MIN_S:g} to {AUDIO_LOCK_MAX_S:g} seconds; "
                               f"this one is {seconds:.1f} s. Trim it or use mux_only.",
                               {"limit": "audio_reference_seconds", "value": round(seconds, 2)})
        items = [("image", picture), ("audio", audio)]
        prompt = f"{AUDIO_LOCK_PROMPT} {(request.prompt or '').strip()}".strip()
        frames = legal_frames(request.frames)
        self.metrics["audio_locked"] = True

        def one(seed: int) -> str:
            refs, _ = self._refs(items)
            return self._render(trace, request, prompt, frames=frames, seed=seed, refs=refs, stem="audio_lock")[0]
        return self._many(request, one)

    def _generate(self, request: ShotRequest, trace: RouteTrace) -> list[RenderedFile]:
        if trace.tool_id == "h3.ref2va.audio_lock":
            return self._audio_lock(request, trace)
        if trace.tool_id == "h3.ref2va.multi_character":  # C7-03 / C13-03: Picture 1 scene, Pictures 2.. portraits
            return self._multi_character(request, trace)
        first = self.asset_path(request.first_frame_asset_id)
        last = self.asset_path(request.last_frame_asset_id)
        frames = legal_frames(request.frames)
        img_first = self._image(first) if first else None
        img_last = self._image(last) if last else None
        return self._many(request, lambda seed: self._render(
            trace, request, request.prompt or "", frames=frames, seed=seed, first=img_first, last=img_last,
            stem="generate")[0])

    def _multi_character(self, request: ShotRequest, trace: RouteTrace) -> list[RenderedFile]:
        """Ref2VA keep_consistent for a shot that names two or more Characters. The references are the approved still
        (Picture 1) then each portrait in order; a legal-but-too-big job fails cleanly (insufficient_memory or
        insufficient_vram, C16) and is never re-routed to FL2VA behind the user's back."""
        extra = getattr(trace, "extra", None) or {}
        images = [self.asset_path(a) for a in extra.get("pictures") or []]
        images += [self.asset_path(a) for a in request.reference_asset_ids if self.asset_path(a) not in images]
        frames = legal_frames(request.frames)
        items = [("image", p) for p in images] + self._voice(request)
        prompt = label_prompt(request.prompt or "", [k for k, _ in items])
        self.metrics["multi_character_pictures"] = len(images)

        def one(seed: int) -> str:
            refs, _ = self._refs(items)
            return self._render(trace, request, prompt, frames=frames, seed=seed, refs=refs, stem="multi")[0]
        return self._many(request, one)

    def _continue(self, request: ShotRequest, trace: RouteTrace) -> list[RenderedFile]:
        src = self.asset_path(request.source_asset_id)
        frames = legal_frames(request.frames)
        overlap = int(request.options.get("overlap_frames") or self.s.H3_CONTINUE_OVERLAP_FRAMES)
        self.metrics["overlap_frames"] = overlap
        pinned = self.asset_path(request.last_frame_asset_id)  # CONT-05 pinned still from a quality reset
        if trace.native:
            tail = media.tail(src, overlap, self._out("continue_ref"))  # video and its audio (CONT-01)
            items = [("video", tail)] + [("image", self.asset_path(a)) for a in request.reference_asset_ids] \
                + ([("image", pinned)] if pinned else []) + self._voice(request)
            prompt = label_prompt(self.s.H3_PROMPT_CONTINUE.format(prompt=request.prompt or "").strip(),
                                  [k for k, _ in items])

            def one(seed: int) -> str:
                refs, _ = self._refs(items)
                return self._render(trace, request, prompt, frames=frames, seed=seed, refs=refs, stem="continue")[0]
            return self._many(request, one, subtype="continuation")
        # Fallback (A19.2): FL2VA from the last frame (or the pinned still); drop that duplicated first frame.
        last_png = pinned or media.frame_at(src, 0, str(Path(self.ctx.out_dir) / f"last_{uuid.uuid4().hex[:6]}.png"),
                                            last=True)
        img = self._image(last_png)

        def one_fb(seed: int) -> str:
            raw = self._render(trace, request, request.prompt or "", frames=frames, seed=seed, first=img,
                               stem="continue_raw")[0]
            return media.trim(raw, 1 / FPS, None, self._out("continue"))
        return self._many(request, one_fb, subtype="continuation")

    def _edit(self, request: ShotRequest, trace: RouteTrace) -> list[RenderedFile]:
        src = self.asset_path(request.source_asset_id)
        in_s, out_s = request.edit_in_ms / 1000, request.edit_out_ms / 1000
        p = media.probe(src)
        out_s = min(out_s, p.duration_s)
        if out_s <= in_s:
            raise RoutingError("source_asset_required", "The edit range is outside the source shot.")
        span_s = out_s - in_s
        frames = frames_to_cover(span_s)
        self.metrics.update(span_s=round(span_s, 3), rendered_frames=frames)
        if trace.native:
            span = media.trim(src, in_s, out_s, self._out("edit_span"))
            items = [("video", span)] + [("image", self.asset_path(a)) for a in request.reference_asset_ids]
            prompt = label_prompt(self.s.H3_PROMPT_EDIT.format(prompt=request.prompt or "").strip(),
                                  [k for k, _ in items])

            def one(seed: int) -> str:
                refs, _ = self._refs(items)
                raw = self._render(trace, request, prompt, frames=frames, seed=seed, refs=refs, stem="edit_raw")[0]
                return media.splice(src, in_s, out_s, media.fit_duration(raw, span_s, self._out("edit_fit")),
                                    self._out("edit"))
            return self._many(request, one)
        work = Path(self.ctx.out_dir)
        a = self._image(media.frame_at(src, in_s, str(work / f"in_{uuid.uuid4().hex[:6]}.png")))
        b = self._image(media.frame_at(src, max(in_s, out_s - 1 / FPS), str(work / f"out_{uuid.uuid4().hex[:6]}.png")))

        def one_fb(seed: int) -> str:
            raw = self._render(trace, request, request.prompt or "", frames=frames, seed=seed, first=a, last=b,
                               stem="edit_raw")[0]
            return media.splice(src, in_s, out_s, media.fit_duration(raw, span_s, self._out("edit_fit")),
                                self._out("edit"))
        return self._many(request, one_fb)

    def _consistent(self, request: ShotRequest, trace: RouteTrace) -> list[RenderedFile]:
        images = [self.asset_path(a) for a in request.reference_asset_ids]
        frames = legal_frames(request.frames)
        if trace.native:
            items = [("image", p) for p in images]
            if request.source_asset_id:
                items.append(("video", self.asset_path(request.source_asset_id)))
            items += self._voice(request)
            prompt = label_prompt(request.prompt or "", [k for k, _ in items])

            def one(seed: int) -> str:
                refs, _ = self._refs(items)
                return self._render(trace, request, prompt, frames=frames, seed=seed, refs=refs,
                                    stem="consistent")[0]
            return self._many(request, one)
        self.ctx.notes.append("fallback uses only the first reference image as the first frame")
        img = self._image(images[0])
        return self._many(request, lambda seed: self._render(
            trace, request, request.prompt or "", frames=frames, seed=seed, first=img, stem="consistent")[0])

    def _restore(self, request: ShotRequest, trace: RouteTrace) -> list[RenderedFile]:
        src = self.asset_path(request.source_asset_id)
        if request.options.get("stage2"):
            return self._stage2(request, src)
        current = src
        mult = request.options.get("rife_multiplier")
        if mult:
            from backend.pipelines.interpolation import get_rife_pipeline

            self._progress(20, f"RIFE {mult}x")
            res = get_rife_pipeline().interpolate(current, multiplier=int(str(mult).rstrip("x")),
                                                  output_dir=self.ctx.out_dir, fps=FPS)
            current = res.output_path
            self.metrics["rife_multiplier"] = int(str(mult).rstrip("x"))
        factor = float(request.options.get("upscale_factor") or self.s.H3_RESTORE_UPSCALE_FACTOR)
        target_h = request.options.get("upscale_target_h")  # EDIT-05: spatial upscale to a target height
        if target_h:
            factor = int(target_h) / media.probe(current).height
        if factor and factor != 1:
            current = self._upscale(request, current, self._out("restore"), target_h=int(target_h) if target_h else None,
                                    factor=None if target_h else factor)
        if current == src:
            raise RoutingError("source_asset_required", "Restore needs an upscale factor or a RIFE multiplier.")
        return [RenderedFile(path=current, role="output", subtype="upscaled")]

    def _upscale(self, request: ShotRequest, src: str, out: str, *, target_h: int | None = None,
                 factor: float | None = None, size: tuple[int, int] | None = None) -> str:
        """Spatial upscale: the registered RelayVSR upscaler when it is installed, otherwise ffmpeg lanczos, labeled
        as the fallback (v1.4 EDIT-05, PREVIEW-05). The H3 model leaves the card first: RelayVSR needs up to 26 GB."""
        from backend.engines import relayvsr

        forced = request.options.get("upscaler") == "lanczos"
        reason = "lanczos was requested" if forced else relayvsr.unavailable_reason()
        if not forced and (reason is None or self.ctx.upscale_runner is not None):
            unload_warm()
            info = relayvsr.upscale(src, out, target_h=target_h, factor=factor, final_size=size,
                                    progress=self._progress, runner=self.ctx.upscale_runner)
            self.metrics["upscale"] = info
            return out
        self._progress(60, "upscale (ffmpeg lanczos fallback)")
        if size:
            media.scale_to(src, int(size[0]), int(size[1]), out)
        elif target_h:
            p = media.probe(src)
            media.scale_to(src, int(round(p.width * target_h / p.height / 2) * 2), int(target_h), out)
        else:
            media.upscale(src, factor or 2.0, out)
        self.metrics["upscale"] = {"tool": "ffmpeg_lanczos", "fallback": True, "fallback_reason": reason}
        return out

    def _stage2(self, request: ShotRequest, src: str) -> list[RenderedFile]:
        """Stage-2 on the promoted take (PREVIEW-05, PREVIEW-06). The H3 3D latent upscaler is not ported; the
        spatial route is RelayVSR when installed (a real upscaler) or the labeled lanczos fallback."""
        from backend.engines import relayvsr

        real = relayvsr.unavailable_reason() is None or self.ctx.upscale_runner is not None
        if not self.s.H3_LATENT_UPSCALER_AVAILABLE and not real and not request.options.get("spatial_fallback"):
            raise RoutingError("capability_unavailable",
                               "No upscaler is installed; choose the lanczos spatial fallback.")
        w, h = (int(v) for v in str(request.options.get("stage2_size") or self.s.H3_STAGE2_SIZE).split("x"))
        self._progress(30, f"Stage 2 to {w}x{h}")
        out = self._upscale(request, src, self._out("stage2"), size=(w, h))
        tool = self.metrics["upscale"].get("tool")
        self.metrics["stage2"] = {"route": "spatial_upscaler" if tool == "relayvsr_x2" else "spatial_fallback",
                                  "tool": tool, "size": f"{w}x{h}", "latent_upscaler": False}
        work = Path(self.ctx.out_dir)
        first = media.frame_at(out, 0, str(work / f"first_{uuid.uuid4().hex[:6]}.png"))
        last = media.frame_at(out, 0, str(work / f"last_{uuid.uuid4().hex[:6]}.png"), last=True)
        return [RenderedFile(path=out, role="output", subtype="upscaled"),
                RenderedFile(path=first, kind="image", role="still", subtype="first_frame"),
                RenderedFile(path=last, kind="image", role="still", subtype="last_frame")]
