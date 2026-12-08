"""LoRA content rating rules: Civitai card first, then source domain, else unrated; preview candidate choice."""
import pytest

from backend import lora_rating as lr


@pytest.mark.parametrize("level,expected", [(1, "PG"), (2, "PG-13"), (4, "R"), (8, "X"), (16, "XXX"), (32, "XXX"),
                                            (7, "R"), (3, "PG-13"), (15, "X"), (0, None), (None, None)])
def test_level_bits_map_to_the_highest_rating(level, expected):
    assert lr.rating_from_level(level) == expected


@pytest.mark.parametrize("name,expected", [("PG", "PG"), ("pg-13", "PG-13"), ("PG13", "PG-13"), ("r", "R"),
                                           ("Adult", "X"), ("x", "X"), ("XXX", "XXX"), ("Mature", "R"),
                                           ("nsfw", "R"), ("sfw", "PG"), ("banana", None), (None, None)])
def test_normalize_rating_accepts_names_and_aliases(name, expected):
    assert lr.normalize_rating(name) == expected


def test_nsfw_is_r_and_up():
    assert [lr.is_nsfw_rating(r) for r in ("PG", "PG-13", "R", "X", "XXX", "Adult")] == [False, False, True, True, True, True]


def _imgs(*levels, kind="image"):
    return [{"url": f"https://image.civitai.com/k/u{i}/original=true/{i}.jpeg", "nsfwLevel": lv, "type": kind}
            for i, lv in enumerate(levels)]


def _d(card, level=None, domain=None, reachable=True):
    r = lr.decide_rating(card, level, domain, civitai_reachable=reachable)
    return r.rating, r.source


def test_card_nsfw_is_r_or_higher_by_the_card_level():
    assert _d(True, 3) == ("R", "civitai_card")
    assert _d(True, None) == ("R", "civitai_card")
    assert _d(True, 4) == ("R", "civitai_card")
    assert _d(True, 7) == ("R", "civitai_card")
    assert _d(True, 31) == ("XXX", "civitai_card")
    assert _d(True, 8) == ("X", "civitai_card")


def test_card_not_nsfw_is_sfw_even_when_the_level_mask_has_mature_bits():
    """Retro Fantasy: card nsfw False, nsfwLevel 7 (PG | PG-13 | R) -> PG-13, SFW, from the card."""
    assert _d(False, 7) == ("PG-13", "civitai_card")
    assert _d(False, 7, "civitai.red") == ("PG-13", "civitai_card")  # the card wins over the domain
    assert _d(False, 1) == ("PG", "civitai_card")
    assert _d(False, None) == ("PG", "civitai_card")
    assert _d(False, 4) == ("PG", "civitai_card")


def test_no_card_signal_falls_back_to_the_source_domain():
    assert _d(None, 7, "civitai.red") == ("R", "civitai_domain")
    assert _d(None, 7, "civitai.com") == ("PG", "civitai_domain")


def test_no_card_signal_and_no_domain_is_unrated():
    assert _d(None, 7, None) == (None, "unknown")
    assert _d(None, None, "example.com") == (None, "unknown")


def test_civitai_api_failure_is_unrated_not_a_silent_default():
    assert _d(None, None, "civitai.com", reachable=False) == (None, "unknown")
    assert _d(False, 7, "civitai.red", reachable=False) == (None, "unknown")


def test_example_images_no_longer_decide_the_rating():
    assert not hasattr(lr, "rating_from_civitai") and not hasattr(lr, "EXAMPLE_SHARE")


def test_preview_matches_the_rating_and_never_exceeds_it():
    imgs = _imgs(1, 2, 4, 8)
    assert lr.pick_previews(imgs, "R")[0]["nsfwLevel"] == 4
    assert lr.pick_previews(imgs, "PG-13")[0]["nsfwLevel"] == 2
    assert all(i["nsfwLevel"] <= 2 for i in lr.pick_previews(imgs, "PG-13"))
    assert lr.pick_previews(_imgs(8, 16), "PG") == []


def test_preview_prefers_a_still_over_a_video_at_the_same_level():
    imgs = _imgs(2, kind="video") + _imgs(2, kind="image")
    assert lr.pick_previews(imgs, "PG-13")[0]["type"] == "image"


def test_thumbnail_url_turns_a_video_into_a_still():
    u = "https://image.civitai.com/key/abc/original=true/144904102.mp4"
    assert lr.thumbnail_url(u) == "https://image.civitai.com/key/abc/anim=false,transcode=true,width=450/144904102.jpeg"
