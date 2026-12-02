"""Speech to text, forced alignment, narration and masks (Phase 4 Note v1.0 N5 to N7).

Engine wrappers follow the model cards (read December 2, 2026):
- Whisper large-v3 turbo through the `transformers` ASR pipeline with word timestamps.
- Qwen3-ASR and Qwen3-ForcedAligner through the `qwen-asr` package (`Qwen3ASRModel`, `Qwen3ForcedAligner`).
- VoxCPM2 through the `voxcpm` package (`VoxCPM.generate`, voice cloning with `reference_wav_path`).
- SAM 3.1 through the `sam3` package (`build_sam3_image_model`, `Sam3Processor.set_text_prompt`). Point and box
  prompts and loading from a local checkpoint are not documented on the pages read: TBD, capability_unavailable.
All heavy imports are lazy; these run only in the audio venv on the gpu_audio worker. Pure helpers (cue shaping,
SRT / WebVTT) are used by the API too.
"""
import re
from dataclasses import dataclass, field
from pathlib import Path

from backend.pipelines.adapters.base import RoutingError

_SENTENCE_END = re.compile(r"[.!?。！？]$")


@dataclass
class Transcript:
    text: str
    words: list = field(default_factory=list)   # [{word, start_ms, end_ms}]
    language: str | None = None
    aligned_by: str | None = None


# --- pure helpers -------------------------------------------------------------------------------------------------
def words_to_cues(words: list[dict], max_chars: int = 84, max_s: float = 6.0) -> list[dict]:
    """Group timed words into subtitle cues: close a cue at sentence end, at max_chars, or at max_s seconds."""
    cues, current = [], []

    def close():
        if current:
            text = " ".join(w["word"].strip() for w in current).strip()
            text = re.sub(r"\s+([,.!?;:])", r"\1", text)
            cues.append({"start_ms": current[0]["start_ms"], "end_ms": current[-1]["end_ms"], "text": text,
                         "words": list(current)})
            current.clear()

    for w in words:
        word = (w.get("word") or "").strip()
        if not word:
            continue
        item = {"word": word, "start_ms": int(w["start_ms"]), "end_ms": int(w["end_ms"])}
        if current:
            length = len(" ".join(x["word"] for x in current)) + 1 + len(word)
            span = (item["end_ms"] - current[0]["start_ms"]) / 1000
            if length > max_chars or span > max_s:
                close()
        current.append(item)
        if _SENTENCE_END.search(word):
            close()
    close()
    return cues


def _norm_word(word: str) -> str:
    return re.sub(r"[^\w']+", "", word, flags=re.UNICODE).lower()


def restore_punctuation(text: str, words: list[dict]) -> list[dict]:
    """The forced aligner returns bare words (measured 2026-12-02: no commas or periods), which merged every
    sentence into one cue. Put the transcript's own tokens, with their punctuation and case, back onto the aligned
    words; timings stay the aligner's. Words that do not match a transcript token are left as they are."""
    import difflib

    tokens = (text or "").split()
    out = [dict(w) for w in words]
    if not tokens or not out:
        return out
    matcher = difflib.SequenceMatcher(a=[_norm_word(t) for t in tokens], b=[_norm_word(w["word"]) for w in out],
                                      autojunk=False)
    for i, j, n in matcher.get_matching_blocks():
        for k in range(n):
            out[j + k]["word"] = tokens[i + k]
    return out


def _ts(ms: int, sep: str) -> str:
    ms = max(0, int(ms))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def to_srt(cues: list) -> str:
    blocks = [f"{i}\n{_ts(c['start_ms'], ',')} --> {_ts(c['end_ms'], ',')}\n{c['text']}\n"
              for i, c in enumerate(cues, start=1)]
    return "\n".join(blocks)


def to_vtt(cues: list) -> str:
    return "WEBVTT\n\n" + "\n".join(f"{_ts(c['start_ms'], '.')} --> {_ts(c['end_ms'], '.')}\n{c['text']}\n"
                                    for c in cues)


def strip_emphasis(text: str) -> str:
    """Note N6-02: `*word*` emphasis marks are kept in the script and removed before synthesis."""
    return re.sub(r"\*([^*\n]+)\*", r"\1", text)


def _seconds_scale(values: list[float], duration_s: float | None) -> float:
    """qwen-asr does not document its time unit; treat values far beyond the audio length as milliseconds."""
    top = max(values or [0])
    return 1.0 if duration_s and top > duration_s * 5 else 1000.0


def _items_to_words(items, duration_s: float | None) -> list[dict]:
    items = list(items or [])
    scale = _seconds_scale([float(getattr(i, "end_time", 0) or 0) for i in items], duration_s)
    return [{"word": str(i.text), "start_ms": int(float(i.start_time) * scale), "end_ms": int(float(i.end_time) * scale)}
            for i in items if str(getattr(i, "text", "")).strip()]


# --- engines (GPU worker only) -------------------------------------------------------------------------------------
def _free() -> None:
    """Return the engine's GPU memory before the next tool loads (dropping a reference is not enough)."""
    import gc

    gc.collect()
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except ImportError:
        pass


class WhisperASR:
    def __init__(self, model_dir: str):
        import torch
        from transformers import pipeline

        self.pipe = pipeline("automatic-speech-recognition", model=model_dir, torch_dtype=torch.float16,
                             device="cuda:0")

    def transcribe(self, wav_path: str, language: str | None = None, duration_s: float | None = None) -> Transcript:
        kwargs = {"return_timestamps": "word", "chunk_length_s": 30}
        if language:
            kwargs["generate_kwargs"] = {"language": language}
        out = self.pipe(wav_path, **kwargs)
        words = [{"word": c["text"], "start_ms": int((c["timestamp"][0] or 0) * 1000),
                  "end_ms": int((c["timestamp"][1] if c["timestamp"][1] is not None else c["timestamp"][0]) * 1000)}
                 for c in out.get("chunks", [])]
        return Transcript(text=out.get("text", "").strip(), words=words, language=language,
                          aligned_by="whisper_word_timestamps")

    def unload(self):
        self.pipe = None
        _free()


class Qwen3ASR:
    def __init__(self, model_dir: str, aligner_dir: str | None = None):
        import torch
        from qwen_asr import Qwen3ASRModel

        kwargs = {"dtype": torch.bfloat16, "device_map": "cuda:0", "max_new_tokens": 1024}
        if aligner_dir:
            kwargs.update(forced_aligner=aligner_dir,
                          forced_aligner_kwargs={"dtype": torch.bfloat16, "device_map": "cuda:0"})
        self.model = Qwen3ASRModel.from_pretrained(model_dir, **kwargs)
        self.aligned = bool(aligner_dir)

    def transcribe(self, wav_path: str, language: str | None = None, duration_s: float | None = None) -> Transcript:
        if self.aligned:
            r = self.model.transcribe(audio=[wav_path], language=[language], return_time_stamps=True)[0]
            stamps = r.time_stamps[0] if r.time_stamps and isinstance(r.time_stamps[0], (list, tuple)) \
                else r.time_stamps
            return Transcript(text=r.text, words=restore_punctuation(r.text, _items_to_words(stamps, duration_s)),
                              language=r.language, aligned_by="qwen3_forced_aligner")
        r = self.model.transcribe(audio=wav_path, language=language)[0]
        return Transcript(text=r.text, language=r.language)

    def unload(self):
        self.model = None
        _free()


class Qwen3Aligner:
    def __init__(self, model_dir: str):
        import torch
        from qwen_asr import Qwen3ForcedAligner

        self.model = Qwen3ForcedAligner.from_pretrained(model_dir, dtype=torch.bfloat16, device_map="cuda:0")

    def align(self, wav_path: str, text: str, language: str, duration_s: float | None = None) -> list[dict]:
        return _items_to_words(self.model.align(audio=wav_path, text=text, language=language)[0], duration_s)

    def unload(self):
        self.model = None
        _free()


class VoxCPM2TTS:
    def __init__(self, model_dir: str):
        from voxcpm import VoxCPM

        self.model = VoxCPM.from_pretrained(model_dir, load_denoiser=False)

    @property
    def sample_rate(self) -> int:
        return int(self.model.tts_model.sample_rate)

    def generate(self, text: str, voice_wav: str | None = None):
        kwargs = {"text": strip_emphasis(text), "cfg_value": 2.0, "inference_timesteps": 10}
        if voice_wav:
            kwargs["reference_wav_path"] = voice_wav
        return self.model.generate(**kwargs)

    def unload(self):
        self.model = None
        _free()


class Sam31Masker:
    """SAM 3.1 image masks from a text prompt and / or a box (verified on the RTX 5090, December 2, 2026).

    The 3.1 release is one merged checkpoint (`sam3.1_multiplex.pt`); the image model reads its `detector.*` weights.
    Four neck weights the image builder expects (`backbone.vision_backbone.convs.3.*`) are not in that file and stay
    at their initial values; text prompts still segmented correctly in the QA run, and the load note records it.
    Inference runs under bf16 autocast, as the upstream examples do (float32 fails with a dtype mismatch).
    Point prompts need the interactive SAM 1 task predictor, which is not wired: capability_unavailable.
    """

    def __init__(self, checkpoint_dir: str):
        import contextlib
        import io as _io

        from sam3.model.sam3_image_processor import Sam3Processor
        from sam3.model_builder import build_sam3_image_model

        ckpt = next(iter(sorted(Path(checkpoint_dir).glob("*.pt"))), None)
        if ckpt is None:
            raise RoutingError("missing_model_piece", "No SAM 3.1 checkpoint (.pt) in the registered folder.",
                               {"machine_key": "sam3_1"})
        said = _io.StringIO()
        with contextlib.redirect_stdout(said):
            model = build_sam3_image_model(checkpoint_path=str(ckpt), load_from_HF=False)
        self.load_note = "checkpoint lacks some image-neck weights" if "missing" in said.getvalue() else None
        self.processor = Sam3Processor(model)

    def mask(self, image_path: str, text: str | None, points=None, box=None):
        if points:
            raise RoutingError("capability_unavailable",
                               "SAM 3.1 point prompts are not wired yet; use a text prompt or a box.")
        if not text and not box:
            raise RoutingError("source_asset_required", "Give a text prompt or a box for the mask.")
        import torch
        from PIL import Image

        image = Image.open(image_path).convert("RGB")
        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.bfloat16):
            state = self.processor.set_image(image)
            out = self.processor.set_text_prompt(state=state, prompt=text) if text else None
            if box:
                x0, y0, x1, y1 = (float(v) for v in box)
                w, h = image.size
                norm = [(x0 + x1) / 2 / w, (y0 + y1) / 2 / h, abs(x1 - x0) / w, abs(y1 - y0) / h]  # cx, cy, w, h
                out = self.processor.add_geometric_prompt(box=norm, label=True, state=state)
        return out["masks"], out["scores"]

    def unload(self):
        self.processor = None
        _free()
