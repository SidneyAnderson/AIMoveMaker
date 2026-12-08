"""LoRA content rating rules: Civitai level mapping, NSFW derivation, preview candidate choice."""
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


def test_flagged_model_is_at_least_r_even_if_examples_are_mild():
    assert lr.rating_from_civitai(True, 3, _imgs(1, 2)) == "R"
    assert lr.rating_from_civitai(True, 31, _imgs(1, 4, 8)) == "X"


def test_unflagged_model_ignores_a_lone_stray_example():
    """Retro Fantasy: 5 PG, 9 PG-13, 1 R example, creator did not flag it NSFW -> PG-13."""
    assert lr.rating_from_civitai(False, 7, _imgs(*([1] * 5 + [2] * 9 + [4]))) == "PG-13"


def test_unflagged_model_with_many_adult_examples_rates_up():
    assert lr.rating_from_civitai(False, 15, _imgs(1, 4, 4, 8, 8)) == "X"
    assert lr.rating_from_civitai(False, 4, _imgs(4, 4, 4)) == "R"


def test_no_examples_falls_back_to_the_version_level_then_pg():
    assert lr.rating_from_civitai(False, 4, []) == "R"
    assert lr.rating_from_civitai(False, None, None) == "PG"
    assert lr.rating_from_civitai(True, None, []) == "R"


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
