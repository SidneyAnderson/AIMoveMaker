"""Image jobs posted for a keyframe wire their stills back to it (NaughtyList run, December 7, 2026: the worker
looked for params["keyframe_id"], which job_service never sends, so no keyframe ever got its candidates)."""
from backend.tasks.generation_tasks import keyframe_candidate_update, keyframe_id_for


def test_keyframe_id_comes_from_the_source_entity():
    assert keyframe_id_for({"source_entity_type": "keyframe", "source_entity_id": "kf1"}) == "kf1"
    assert keyframe_id_for({"keyframe_id": "kf2", "source_entity_type": "keyframe", "source_entity_id": "kf1"}) == "kf2"
    assert keyframe_id_for({"source_entity_type": "videoclip", "source_entity_id": "c1"}) is None


def test_fresh_render_replaces_the_carousel():
    assert keyframe_candidate_update("old", ["old", "x"], "t2i", ["a", "b"]) == ("a", ["a", "b"])
    assert keyframe_candidate_update(None, [], "t2i", ["a"]) == ("a", ["a"])


def test_edit_keeps_the_original_as_an_alternative():
    sel, cands = keyframe_candidate_update("up", [], "inpaint", ["e1"])
    assert sel == "e1" and cands == ["up", "e1"]
    sel, cands = keyframe_candidate_update("b", ["a", "b"], "outpaint", ["e2"])
    assert sel == "e2" and cands == ["a", "b", "e2"]


def test_nothing_new_changes_nothing():
    assert keyframe_candidate_update("a", ["a"], "t2i", []) == ("a", ["a"])
