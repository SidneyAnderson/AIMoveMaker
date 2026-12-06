"""Shared workflow-profile validator (PRD addendum v1.4 OUTPUT-01 to OUTPUT-04; v1.5 B3).

Pure Python with no database or HTTP imports, so the API and the GPU worker run the same checks. It takes a
WorkflowProfile row or a plain dict with the same keys and returns a list of issues; callers decide how to surface
them (the API raises the first error as HTTP 422, preflight returns warnings).
"""
from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True)
class ProfileIssue:
    severity: str  # "error" | "warning"
    error_code: str
    message: str
    detail: dict = field(default_factory=dict)


def _get(profile: Any, key: str, default: Any = None) -> Any:
    if isinstance(profile, Mapping):
        return profile.get(key, default)
    return getattr(profile, key, default)


def is_17n_plus_5(frames: int) -> bool:
    """H3 frame series 5, 22, 39, 56, ... (v1.4 OUTPUT-04; 124 = 17*7+5 was measured in Phase 0)."""
    return frames >= 5 and (frames - 5) % 17 == 0


def nearest_17n_plus_5(frames: int) -> int:
    n = max(0, round((frames - 5) / 17))
    return 17 * n + 5


def validate_against_profile(
    profile: Any,
    *,
    width: int | None = None,
    height: int | None = None,
    frames: int | None = None,
    fps: int | None = None,
    mode: str | None = None,
) -> list[ProfileIssue]:
    issues: list[ProfileIssue] = []
    profile_key = _get(profile, "profile_key")

    if mode is not None:
        supported = list(_get(profile, "supported_modes") or [])
        if mode not in supported:
            issues.append(ProfileIssue("error", "mode_not_in_profile",
                                       f"Route '{mode}' is not supported by profile {profile_key}.",
                                       {"mode": mode}))

    if fps is not None:
        legal_fps = list(_get(profile, "legal_fps") or [])
        if legal_fps and fps not in legal_fps:
            issues.append(ProfileIssue("error", "profile_limit_violation",
                                       f"fps {fps} is not allowed; legal fps: {legal_fps}.",
                                       {"limit": "fps", "value": fps, "allowed": legal_fps}))

    if frames is not None:
        rule = _get(profile, "frame_count_rule") or "any"
        if frames < 1:
            issues.append(ProfileIssue("error", "profile_limit_violation", "frames must be at least 1.",
                                       {"limit": "frames", "value": frames}))
        elif rule == "series_17n_plus_5" and not is_17n_plus_5(frames):
            nearest = nearest_17n_plus_5(frames)
            issues.append(ProfileIssue("error", "profile_limit_violation",
                                       f"frames {frames} is not in the 17n+5 series; nearest is {nearest}.",
                                       {"limit": "frame_count_rule", "value": frames, "nearest": nearest}))
        # custom_frame_rule may carry a measured range {"min", "max"} (H3: 124 to 345, v1.5 B3-03). Other custom
        # semantics are TBD (v1.4 A5.3.1) and not enforced.
        bounds = _get(profile, "custom_frame_rule") or {}
        lo, hi = bounds.get("min"), bounds.get("max")
        if frames >= 1 and ((lo is not None and frames < lo) or (hi is not None and frames > hi)):
            issues.append(ProfileIssue("error", "profile_limit_violation",
                                       f"frames {frames} is outside {lo} to {hi} for this profile.",
                                       {"limit": "frame_range", "value": frames, "min": lo, "max": hi}))

    if width is not None or height is not None:
        if not width or not height or width < 1 or height < 1:
            issues.append(ProfileIssue("error", "profile_limit_violation",
                                       "width and height must both be positive.",
                                       {"limit": "resolution", "width": width, "height": height}))
        else:
            legal = list(_get(profile, "legal_resolutions") or [])
            verified = [r for r in legal if r.get("is_verified")]
            offered = any(r.get("width") == width and r.get("height") == height for r in legal)
            if legal and not offered:
                allowed = [f"{r.get('width')}x{r.get('height')}" for r in legal]
                issues.append(ProfileIssue(
                    "error", "profile_limit_violation",
                    f"{width}x{height} is not a resolution this profile offers.",
                    {"limit": "resolution", "width": width, "height": height, "allowed": allowed}))
            elif legal and not any(r.get("width") == width and r.get("height") == height for r in verified):
                issues.append(ProfileIssue(
                    "warning", "profile_unverified",
                    f"{width}x{height} has not been measured on this hardware; VRAM fit is unverified.",
                    {"width": width, "height": height,
                     "verified": [f"{r.get('width')}x{r.get('height')}" for r in verified]}))

    params = {"width": width, "height": height, "frames": frames, "fps": fps, "mode": mode}
    for combo in _get(profile, "blocked_combinations") or []:
        keys = [k for k in combo if k in params]
        if keys and all(params[k] is not None and params[k] == combo[k] for k in keys):
            issues.append(ProfileIssue("error", "known_bad_combination",
                                       "This combination is listed as known bad for the profile.",
                                       {"combination": combo}))
    return issues


def first_error(issues: list[ProfileIssue]) -> ProfileIssue | None:
    return next((i for i in issues if i.severity == "error"), None)
