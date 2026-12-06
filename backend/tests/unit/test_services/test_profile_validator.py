"""Shared profile validator (OUTPUT-01 to OUTPUT-04)."""
from backend.profile_validator import first_error, is_17n_plus_5, nearest_17n_plus_5, validate_against_profile

H3 = {
    "profile_key": "h3_default",
    "supported_modes": ["t2va", "fl2va", "ref2va"],
    "legal_fps": [24],
    "frame_count_rule": "series_17n_plus_5",
    "legal_resolutions": [{"width": 1024, "height": 576, "is_verified": True}],
    "blocked_combinations": [],
}


def test_17n_plus_5_series():
    assert [f for f in range(1, 130) if is_17n_plus_5(f)] == [5, 22, 39, 56, 73, 90, 107, 124]
    assert nearest_17n_plus_5(121) == 124


def test_measured_tuple_passes_cleanly():
    assert validate_against_profile(H3, width=1024, height=576, frames=124, fps=24, mode="ref2va") == []


def test_errors_and_warnings():
    err = first_error(validate_against_profile(H3, frames=121))
    assert err.error_code == "profile_limit_violation" and err.detail["nearest"] == 124
    assert first_error(validate_against_profile(H3, fps=30)).error_code == "profile_limit_violation"
    assert first_error(validate_against_profile(H3, mode="t2v")).error_code == "mode_not_in_profile"
    issues = validate_against_profile(H3, width=1280, height=720)
    assert [(i.severity, i.error_code) for i in issues] == [("error", "profile_limit_violation")]
    legal = {**H3, "legal_resolutions": [
        {"width": 1024, "height": 576, "is_verified": True},
        {"width": 1344, "height": 768, "is_verified": False}]}
    unverified = validate_against_profile(legal, width=1344, height=768)
    assert [(i.severity, i.error_code) for i in unverified] == [("warning", "profile_unverified")]


def test_measured_frame_range():
    profile = {**H3, "custom_frame_rule": {"min": 124, "max": 345}}
    assert first_error(validate_against_profile(profile, frames=124)) is None
    assert first_error(validate_against_profile(profile, frames=345)) is None
    for frames in (22, 107, 362):  # in the series but outside the 5 to 15 s range the pipeline accepts
        err = first_error(validate_against_profile(profile, frames=frames))
        assert err.error_code == "profile_limit_violation" and err.detail["limit"] == "frame_range"


def test_blocked_combination():
    profile = {**H3, "blocked_combinations": [{"width": 1024, "height": 576, "frames": 22}]}
    assert first_error(validate_against_profile(profile, width=1024, height=576, frames=22)).error_code == \
        "known_bad_combination"
    assert first_error(validate_against_profile(profile, width=1024, height=576, frames=124)) is None
