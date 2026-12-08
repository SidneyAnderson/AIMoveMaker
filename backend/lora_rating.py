"""Content ratings for LoRAs (owner request December 8, 2026).

A LoRA carries a content rating that matches Civitai's browsing levels: PG, PG-13, R, X, XXX. R and up is NSFW.
`nsfw_flag` is derived from the rating; the user can override either in the app (rating_source becomes "user" and
a later Civitai refresh never changes it). Civitai data supplies the rating and the preview image on import.
"""
from __future__ import annotations

import math
import re

RATINGS = ("PG", "PG-13", "R", "X", "XXX")
NSFW_RATINGS = frozenset({"R", "X", "XXX"})
DEFAULT_RATING = "PG"
RATING_SOURCES = ("default", "civitai", "user")

# Civitai's nsfwLevel is a bit mask. 32 is "blocked", which is treated as the strictest rating.
LEVEL_BITS = ((1, "PG"), (2, "PG-13"), (4, "R"), (8, "X"), (16, "XXX"), (32, "XXX"))
_ALIASES = {
    "pg": "PG", "g": "PG", "sfw": "PG", "safe": "PG", "none": "PG",
    "pg13": "PG-13", "pg-13": "PG-13", "pg_13": "PG-13", "soft": "PG-13",
    "r": "R", "mature": "R", "nsfw": "R",
    "x": "X", "adult": "X",
    "xxx": "XXX",
}
# Share of a version's example images that must reach a level before the LoRA as a whole gets that level when its
# creator has not flagged the model NSFW. One stray R-rated example among many PG ones does not make a style LoRA R.
EXAMPLE_SHARE = 0.20


def normalize_rating(value: str | None) -> str | None:
    """A rating name or common alias (Adult, Mature, NSFW) as one of RATINGS; None when it is not recognised."""
    if value is None:
        return None
    v = str(value).strip()
    if v.upper() in RATINGS:
        return v.upper()
    return _ALIASES.get(re.sub(r"\s+", "", v.lower()))


def is_nsfw_rating(rating: str | None) -> bool:
    return normalize_rating(rating) in NSFW_RATINGS


def rank(rating: str) -> int:
    return RATINGS.index(rating)


def rating_from_level(level: int | None) -> str | None:
    """Highest rating named by a Civitai nsfwLevel bit mask (or a single level); None for 0 / missing."""
    if not level or level < 0:
        return None
    out = None
    for bit, name in LEVEL_BITS:
        if level & bit:
            out = name
    return out


def rating_from_civitai(model_nsfw: bool | None, version_level: int | None, images: list[dict] | None) -> str:
    """The LoRA's rating from Civitai data.

    - The creator flagged the model NSFW: the highest level of its examples, and never below R.
    - Otherwise: the highest level that at least EXAMPLE_SHARE of the example images reach (a lone stray example does
      not count). With no examples, the version's own nsfwLevel decides.
    """
    levels = [rating_from_level(i.get("nsfwLevel")) for i in (images or [])]
    levels = [lv for lv in levels if lv]
    if model_nsfw:
        top = max(levels, key=rank) if levels else (rating_from_level(version_level) or "R")
        return top if rank(top) >= rank("R") else "R"
    if not levels:
        return rating_from_level(version_level) or DEFAULT_RATING
    need = max(1, math.ceil(round(len(levels) * EXAMPLE_SHARE, 6)))  # ceil(share * n), at least one image
    for name in reversed(RATINGS):
        if sum(1 for lv in levels if rank(lv) >= rank(name)) >= need:
            return name
    return DEFAULT_RATING


def thumbnail_url(url: str, width: int = 450) -> str:
    """Civitai CDN still of an image or video: `anim=false,transcode=true` turns an mp4 into a jpeg frame."""
    return re.sub(r"/original=true/(\d+)\.\w+$", rf"/anim=false,transcode=true,width={width}/\1.jpeg", url)


def pick_previews(images: list[dict] | None, rating: str, limit: int = 4) -> list[dict]:
    """Candidate preview images, best first: an example whose own level matches the LoRA's rating, then the closest
    level below it. An example rated above the LoRA is never used. Stills come before videos."""
    cands = []
    for i in images or []:
        lv = rating_from_level(i.get("nsfwLevel")) or "PG"
        if not i.get("url") or rank(lv) > rank(rating):
            continue
        cands.append((rank(rating) - rank(lv), 0 if i.get("type") in (None, "image") else 1, len(cands), i))
    cands.sort(key=lambda c: c[:3])
    return [c[3] for c in cands[:limit]]
