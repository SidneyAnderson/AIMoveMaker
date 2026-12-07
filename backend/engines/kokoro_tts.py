"""Kokoro-82M narration (trailer feature 5): a small local TTS (Apache-2.0, 24 kHz), no cloud keys, no ComfyUI.

The Producer's preview herald stems were made with Kokoro (voices bm_george / bm_lewis, British English), so the
same voices can be used in the app. Everything is loaded from the local folder; HF_HUB_OFFLINE is forced so a
missing file fails instead of downloading.
"""
from __future__ import annotations

import os
from pathlib import Path

DEFAULT_VOICE = "bm_george"
SAMPLE_RATE = 24000


def lang_for_voice(voice: str) -> str:
    """Kokoro voices are prefixed by language: a* American English, b* British English, and so on."""
    return (voice or DEFAULT_VOICE)[0].lower()


def voice_path(model_dir: str, voice: str) -> str:
    p = Path(model_dir) / "voices" / f"{voice}.pt"
    if not p.is_file():
        raise FileNotFoundError(f"Kokoro voice {voice} is not in {p.parent}")
    return str(p)


def list_voices(model_dir: str) -> list[str]:
    d = Path(model_dir) / "voices"
    return sorted(p.stem for p in d.glob("*.pt")) if d.is_dir() else []


class KokoroTTS:
    sample_rate = SAMPLE_RATE

    def __init__(self, model_dir: str, voice: str | None = None, speed: float = 1.0):
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        import torch
        from kokoro import KModel, KPipeline

        cfg = Path(model_dir) / "config.json"
        weights = next(iter(sorted(Path(model_dir).glob("kokoro-*.pth"))), None)
        if not cfg.is_file() or weights is None:
            raise FileNotFoundError(f"Kokoro needs config.json and kokoro-*.pth in {model_dir}")
        self.model_dir = model_dir
        self.voice = voice or DEFAULT_VOICE
        self.speed = float(speed or 1.0)
        device = "cuda" if torch.cuda.is_available() else "cpu"
        self.model = KModel(repo_id="hexgrad/Kokoro-82M", config=str(cfg), model=str(weights)).to(device).eval()
        self.pipeline = KPipeline(lang_code=lang_for_voice(self.voice), repo_id="hexgrad/Kokoro-82M",
                                  model=self.model)

    def generate(self, text: str, voice_wav: str | None = None):
        import numpy as np

        if voice_wav:
            raise ValueError("Kokoro has preset voices only; use voxcpm2 to clone a voice.")
        vp = voice_path(self.model_dir, self.voice)
        chunks = [r.audio.detach().cpu().numpy() if hasattr(r.audio, "detach") else np.asarray(r.audio)
                  for r in self.pipeline(text, voice=vp, speed=self.speed) if r.audio is not None]
        if not chunks:
            raise RuntimeError("Kokoro returned no audio for this line.")
        a = np.concatenate(chunks).astype("float32")
        peak = float(np.abs(a).max()) or 1.0
        return a / peak * 0.8

    def unload(self):
        self.model = None
        self.pipeline = None
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:  # noqa: BLE001
            pass
