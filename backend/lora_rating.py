"""Content ratings for LoRAs (owner request December 8, 2026).

A LoRA carries a content rating that matches Civitai's browsing levels: PG, PG-13, R, X, XXX. R and up is NSFW.
`nsfw_flag` is derived from the rating; the user can override either in the app (rating_source becomes "user" and
a later Civitai refresh never changes it). Civitai data supplies the rating and the preview image on import.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from backend.integrations.civitai import NSFW_DOMAINS, SFW_DOMAINS

RATINGS = ("PG", "PG-13", "R", "X", "XXX")
NSFW_RATINGS = frozenset({"R", "X", "XXX"})
DEFAULT_RATING = "PG"

# Civitai's nsfwLevel is a bit mask. 32 is "blocked", which is treated as the strictest rating.
LEVEL_BITS = ((1, "PG"), (2, "PG-13"), (4, "R"), (8, "X"), (16, "XXX"), (32, "XXX"))
_ALIASES = {
    "pg": "PG", "g": "PG", "sfw": "PG", "safe": "PG", "none": "PG",
    "pg13": "PG-13", "pg-13": "PG-13", "pg_13": "PG-13", "soft": "PG-13",
    "r": "R", "mature": "R", "nsfw": "R",
    "x": "X", "adult": "X",
    "xxx": "XXX",
}
RATING_SOURCES = ("default", "civitai", "civitai_card", "civitai_domain", "unknown", "user")
# rating_source values written by the Civitai rules below. "civitai" is the legacy value from the example-image rule
# (December 8, 2026, PR #44); a refresh replaces it with civitai_card / civitai_domain / unknown.
CIVITAI_SOURCES = ("civitai", "civitai_card", "civitai_domain")
SOURCE_CARD = "civitai_card"
SOURCE_DOMAIN = "civitai_domain"
SOURCE_UNKNOWN = "unknown"
SOURCE_USER = "user"

# Civitai nsfwLevel bits that are mature (R, X, XXX, Blocked) and the ones that are SFW (PG, PG-13).
NSFW_LEVEL_BITS = 4 | 8 | 16 | 32
SFW_LEVEL_BITS = 1 | 2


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


@dataclass(frozen=True)
class RatingDecision:
    """rating is None when nothing decided it: the LoRA is unrated and the app asks the user."""
    rating: str | None
    source: str  # civitai_card | civitai_domain | unknown


def card_rating(card_nsfw: bool, level: int | None) -> str:
    """The rating from the Civitai model card's own NSFW flag.

    - Card says NSFW: R or higher. The card's nsfwLevel (a bit mask that is the union of its examples' levels) picks
      R / X / XXX when it names one of them; otherwise R.
    - Card says not NSFW: SFW. PG-13 when nsfwLevel includes PG-13, otherwise PG. Mature bits in nsfwLevel do not
      count here: they come from stray examples, and the card itself says the model is not NSFW.
    """
    if card_nsfw:
        top = None
        for bit, name in LEVEL_BITS:
            if level and level & bit & NSFW_LEVEL_BITS:
                top = name
        return top or "R"
    return "PG-13" if level and level & 2 else "PG"


def decide_rating(card_nsfw: bool | None, level: int | None, domain: str | None,
                  civitai_reachable: bool = True) -> RatingDecision:
    """Civitai rating rule (owner request December 8, 2026): the model card first, then the source domain.

    1. The card's NSFW flag (`model.nsfw` in the API) decides when it is present: civitai_card.
    2. Otherwise the site the LoRA came from decides: civitai.red -> R (NSFW), civitai.com -> PG (SFW): civitai_domain.
    3. Neither (no recognizable civitai.com / civitai.red URL, e.g. a local file): unrated (unknown). The app asks the
       user; until then it is shown as NSFW (blurred, NSFW tab).
    Example images are not used.
    """
    if not civitai_reachable:
        # Civitai could not be read: neither check can be trusted, so the LoRA is unrated.
        return RatingDecision(None, SOURCE_UNKNOWN)
    if isinstance(card_nsfw, bool):
        return RatingDecision(card_rating(card_nsfw, level), SOURCE_CARD)
    if domain in NSFW_DOMAINS:
        return RatingDecision("R", SOURCE_DOMAIN)
    if domain in SFW_DOMAINS:
        return RatingDecision("PG", SOURCE_DOMAIN)
    return RatingDecision(None, SOURCE_UNKNOWN)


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
