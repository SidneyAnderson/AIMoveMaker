"""Phase 4 Note N1/N2: structured H3 prompt validation and rendering, RefMods shape."""
from backend.h3_prompt import (
    refmod_slots, render_h3_prompt, validate_refmods, validate_structured_prompt, weighted_refmods,
)

GOOD = {
    "version": 1,
    "subject_definitions": [{"tag": "Subject 1", "text": "A young knight in silver armor"}],
    "summary": "<Subject 1> enters an enchanted forest.",
    "retention_analysis": "Keep the armor details.",
    "detailed_description": "[Shot 1] Wide establishing shot. [Shot 2] <Subject 1> says <d>[English: Who goes there?]",
    "overall_soundscape": "Birds, wind.",
    "non_diegetic_music": "",
}


def test_valid_prompt_and_render():
    assert validate_structured_prompt(GOOD) == []
    text = render_h3_prompt(GOOD)
    assert text.startswith("Subject definitions: <Subject 1>: A young knight")
    assert "Summary: <Subject 1> enters" in text and "Non-diegetic music" not in text
    assert text.index("Summary") < text.index("Retention analysis") < text.index("Detailed description")


def test_shot_gap_dialogue_and_refs():
    bad = {**GOOD, "detailed_description": "[Shot 1] a. [Shot 3] b."}
    assert any("expected [Shot 2]" in p for p in validate_structured_prompt(bad))
    bad = {**GOOD, "detailed_description": "[Shot 1] he says <d>[no colon here]"}
    assert any("<d>[Language: text]" in p for p in validate_structured_prompt(bad))
    bad = {**GOOD, "summary": "<Subject 2> and <Picture 1> walk."}
    problems = validate_structured_prompt(bad)
    assert any("<Subject 2>" in p for p in problems) and any("<Picture 1>" in p for p in problems)
    assert validate_structured_prompt(bad, [{"slot": "Picture 1", "asset_id": "a"}],
                                      0) == [p for p in problems if "Picture" not in p]


def test_required_and_lengths():
    problems = validate_structured_prompt({"version": 1, "summary": "x" * 601})
    assert any("Summary is 601" in p for p in problems) and any("Detailed description is required" in p
                                                                for p in problems)
    assert validate_structured_prompt("text") == ["The structured prompt must be an object."]


def test_refmods():
    mods = [{"slot": "Picture 2", "asset_id": "b", "weight": 0.6}, {"slot": "Picture 1", "asset_id": "a"},
            {"slot": "Audio 1", "asset_id": "v"}]
    assert validate_refmods(mods) == []
    assert refmod_slots(mods) == (["a", "b"], "v")
    assert [m["slot"] for m in weighted_refmods(mods)] == ["Picture 2"]
    assert len(validate_refmods([{"slot": "Video 1", "asset_id": "x", "weight": 2}])) == 2
