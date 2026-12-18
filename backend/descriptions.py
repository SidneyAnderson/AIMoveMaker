"""Human-readable descriptions for models and LoRAs (owner request, December 8, 2026).

Every `model_registry` and `lora_registry` row has a nullable plain-text `description`, shown and editable in the
Model library. NULL means "not written yet"; the app fills it from what it knows. An empty string means the user cleared
it on purpose and is never refilled. Nothing here overwrites text that is already set.

Sources, in order:
- shipped pack rows: `BUILTIN_DESCRIPTIONS` (written from the PRD and the code, not invented);
- imports: the Civitai model/version description (HTML stripped) or the Hugging Face model card summary, plus type
  and base model;
- character LoRAs: "Character LoRA for <name> (FLUX.1 Dev)";
- anything else: a short factual line from the row's own fields.
"""
import html
import re
from html.parser import HTMLParser

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

DESCRIPTION_MAX_CHARS = 500   # automatic summaries
DESCRIPTION_FIELD_MAX = 2000  # what a user may type

_BLOCK_TAGS = {"p", "br", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "hr"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
        elif tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def strip_html(text: str | None) -> str:
    """Plain text from an HTML fragment: tags dropped, entities decoded, whitespace collapsed."""
    if not text:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(text)
        parser.close()
        out = "".join(parser.parts)
    except Exception:  # noqa: BLE001 - malformed markup: fall back to a regex strip
        out = re.sub(r"<[^>]*>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(out)).strip()


def truncate(text: str, limit: int = DESCRIPTION_MAX_CHARS) -> str:
    """Cut at a sentence end when one falls in the last third, else at a word, with an ellipsis."""
    text = text.strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    sentence = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if sentence >= limit * 2 // 3:
        return cut[: sentence + 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > 0 else cut).rstrip(" ,;:-") + "…"


def strip_markdown(text: str | None) -> str:
    """Plain text from a Hugging Face model card: front matter, code, images, links and headings removed."""
    if not text:
        return ""
    text = re.sub(r"\A---\s*\n.*?\n---\s*\n", "", text, flags=re.S)       # YAML front matter
    text = re.sub(r"```.*?```", " ", text, flags=re.S)                       # code blocks
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)                        # images
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)                     # links keep their label
    text = strip_html(text)
    text = re.sub(r"^\s*#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"[*_`>|]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def build_import_description(*, kind: str, base_model: str | None, source_metadata: dict | None,
                             display_name: str | None = None) -> str:
    """Short plain-text summary for an imported model or LoRA (cap about 500 characters).

    `kind` is "lora" or "model". The author text comes from Civitai (`source_metadata["civitai"]["description"]`, HTML)
    or a Hugging Face card (`source_metadata["huggingface"]["card"]`, Markdown). The lead states type and base model."""
    meta = source_metadata or {}
    civ = meta.get("civitai") or {}
    hf = meta.get("huggingface") or {}
    base = base_model or civ.get("base_model") or hf.get("base_model")
    what = ("LoRA" if kind == "lora" else "Video model") + (f" for {base}" if base else "")
    if civ:
        source = "Civitai"
    elif hf:
        source = "Hugging Face"
    else:
        source = "a local file"
    lead = f"{what}, imported from {source}."
    author = ""
    if civ.get("description"):
        author = strip_html(civ["description"])
    elif hf.get("card"):
        author = strip_markdown(hf["card"])
    elif hf.get("summary"):
        author = strip_markdown(hf["summary"])
    if not author:
        return lead
    # An author text that just repeats the name adds nothing.
    if display_name and author.lower().strip(" .") == display_name.lower().strip(" ."):
        return lead
    return truncate(f"{lead} {author}", DESCRIPTION_MAX_CHARS)


def character_lora_description(character_name: str, base_model: str | None = None) -> str:
    return f"Character LoRA for {character_name} ({base_model or 'FLUX.1 Dev'})."


def generic_description(*, kind: str, row) -> str:
    """Last resort: one factual line from the row's own fields."""
    base = getattr(row, "base_model", None)
    if kind == "lora":
        return f"LoRA for {base or row.architecture}. Edit this to say what it does."
    typ = getattr(row, "type", "model")
    role = getattr(row, "role", None)
    bits = [f"{typ.capitalize()} model", f"({row.architecture})"]
    if role and role != "generator":
        bits.append(f"role: {role.replace('_', ' ')}")
    return " ".join(bits) + ". Edit this to say what it is for."


# ---------------------------------------------------------------------------
# Shipped pack descriptions, keyed by machine_key. Sources: PRD addendum v1.5 (H3, RelayVSR), v1.6 (FLUX, image
# routing), AGENTS.md, and the adapters in backend/pipelines and backend/engines.
# ---------------------------------------------------------------------------

_H3_VARIANT = {
    "turbo4": "its fastest base: 4 denoising steps",
    "turbo8": "the 8-step turbo base, the default for new movies: close to the quality base at under half its time",
    "quality": "the quality base: 20 steps, no turbo, the slowest",
}
_H3_FL2VA = ("MiniMax H3 video model, first/last-frame partition (FL2VA), {variant}. Renders a clip with its own audio "
             "from a prompt, optionally anchored on a first and last frame. The app uses it to generate shots.")
_H3_REF2VA = ("MiniMax H3 video model, reference partition (Ref2VA), {variant}. Renders video and audio guided by "
              "reference images or clips so characters and voices stay consistent. The app uses it to continue a "
              "shot, edit a shot and keep it consistent.")

BUILTIN_DESCRIPTIONS: dict[str, str] = {
    **{f"minimax_h3_{v}_fl2va": _H3_FL2VA.format(variant=t) for v, t in _H3_VARIANT.items()},
    **{f"minimax_h3_{v}_ref2va": _H3_REF2VA.format(variant=t) for v, t in _H3_VARIANT.items()},
    "minimax_h3_text_encoder": (
        "Qwen3-VL text encoder (NVFP4) that reads the prompt for every H3 render. Every H3 video model needs it."),
    "minimax_h3_video_vae": (
        "H3 video VAE. Turns H3's internal latent video into the frames you see. Every H3 video model needs it."),
    "minimax_h3_audio_vae": (
        "H3 audio VAE. Turns H3's internal latent audio into the sound track. Every H3 video model needs it."),
    "krea_2_turbo": (
        "Krea 2 Turbo text-to-image model. Optional: it is never a default and is used only when you pick it for a "
        "still. Needs the Krea 2 Community License acknowledged."),
    "krea_2_raw": (
        "Krea 2 Raw, the undistilled Krea 2 base. Kept as a LoRA training base, not used to render stills."),
    "z_image_turbo": (
        "Z-Image-Turbo, a fast text-to-image model (Apache-2.0). The app uses it for plates, backgrounds, props and "
        "other non-character stills when MiniMax-H3-Image is not available."),
    "flux_3_image_klein": (
        "FLUX 3 Image Klein, an image editor. The app uses it to edit a finished still: add or remove props, "
        "wardrobe and background items. It never loads character LoRAs."),
    "flux_3_image_klein_base": (
        "FLUX 3 Image Klein base, the undistilled Klein checkpoint. Kept as a LoRA training base, not used to render "
        "stills."),
    "minimax_h3_image": (
        "MiniMax-H3-Image, MiniMax's image model; it shares the H3 text encoder. First choice for plates and "
        "backgrounds once its local runtime is wired. It is registered but not offered yet."),
    "flux1_dev": (
        "FLUX.1 Dev. Used only for character LoRA stills: it renders a named Character with its FLUX likeness LoRA. "
        "Not a default for any other still. Needs the FLUX.1 Dev license acknowledged."),
    "whisper_large_v3_turbo": (
        "Whisper large-v3 turbo, a speech-to-text model. Transcribes dialogue and voice-over audio; one of the two "
        "transcription engines."),
    "qwen3_asr_1_7b": (
        "Qwen3-ASR 1.7B, a speech-to-text model. The alternative transcription engine to Whisper."),
    "qwen3_forced_aligner_0_6b": (
        "Qwen3 ForcedAligner 0.6B. After transcription it gives every word a start and end time in the audio."),
    "voxcpm2": (
        "VoxCPM2, a text-to-speech model for narration and dialogue, with voice cloning from a reference clip."),
    "kokoro_82m": (
        "Kokoro-82M, a small, fast text-to-speech model with preset voices. Used for lightweight narration, such as "
        "trailer voice-over."),
    "sam3_1": (
        "SAM 3.1 (Segment Anything), makes a mask of the person or object a text prompt names. The weights are gated "
        "on Hugging Face; the row stays inactive until the license is accepted and they are installed."),
    "relayvsr_x2": (
        "RelayVSR X2, the 2x spatial video upscaler for H3 output (Apache-2.0). Sharpens edges rather than inventing "
        "texture. The H3 model is unloaded from the GPU while it runs."),
}


def builtin_description(machine_key: str | None) -> str | None:
    return BUILTIN_DESCRIPTIONS.get(machine_key) if machine_key else None


# ---------------------------------------------------------------------------
# Backfill (runs at app start and from the seed): fills NULL descriptions only.
# ---------------------------------------------------------------------------

async def backfill_descriptions(session: AsyncSession) -> dict:
    """Fill every NULL description on model_registry and lora_registry. Idempotent; never touches text that is set
    (an empty string means the user cleared it). The caller commits."""
    from backend.models.character import Character, CharacterLoRA
    from backend.models.lora_registry import LoRARegistry
    from backend.models.model_import import ModelImport
    from backend.models.model_registry import ModelRegistry

    counts = {"models": 0, "loras": 0}

    imports_by_model: dict[str, ModelImport] = {}
    imports_by_lora: dict[str, ModelImport] = {}
    for imp in (await session.execute(select(ModelImport))).scalars().all():
        if imp.model_id:
            imports_by_model[imp.model_id] = imp
        if imp.lora_id:
            imports_by_lora[imp.lora_id] = imp

    models = (await session.execute(
        select(ModelRegistry).where(ModelRegistry.description.is_(None)))).scalars().all()
    for row in models:
        text = builtin_description(row.machine_key)
        if text is None:
            imp = imports_by_model.get(row.id)
            if imp is not None and imp.source_metadata:
                text = build_import_description(kind="model", base_model=row.base_model,
                                                source_metadata=imp.source_metadata, display_name=row.display_name)
        row.description = text or generic_description(kind="model", row=row)
        counts["models"] += 1

    loras = (await session.execute(
        select(LoRARegistry).where(LoRARegistry.description.is_(None)))).scalars().all()
    for row in loras:
        text = None
        imp = imports_by_lora.get(row.id)
        if imp is not None and imp.source_metadata:
            text = build_import_description(kind="lora", base_model=row.base_model,
                                            source_metadata=imp.source_metadata, display_name=row.display_name)
        if text is None:
            link = (await session.execute(
                select(CharacterLoRA, Character).join(Character, Character.id == CharacterLoRA.character_id)
                .where(CharacterLoRA.lora_id == row.id).order_by(Character.name))).first()
            if link is not None:
                text = character_lora_description(link[1].name, link[0].base_model or row.base_model)
        row.description = text or generic_description(kind="lora", row=row)
        counts["loras"] += 1

    if counts["models"] or counts["loras"]:
        await session.flush()
        logger.info("Filled missing model/LoRA descriptions", extra=counts)
    return counts
