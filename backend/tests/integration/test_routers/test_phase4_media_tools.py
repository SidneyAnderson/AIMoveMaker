"""Phase 4 Note v1.0 N5 to N7: captions, narration and masks with fake engines (no GPU, no weights)."""
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.engines import media
from backend.engines.audio_tools import (
    Transcript, _items_to_words, restore_punctuation, strip_emphasis, to_srt, to_vtt, words_to_cues,
)
from backend.models.asset import Asset
from backend.models.audio_clip import AudioClip
from backend.models.job import Job
from backend.models.track import Track
from backend.tasks.audio_tasks import execute_narration, execute_segmentation, execute_transcription
from backend.tests.integration.test_routers.test_phase3_operations import _asset, _err, _png, _setup

pytestmark = pytest.mark.skipif(not media.available(), reason="ffmpeg not installed")


def _w(word, s, e):
    return {"word": word, "start_ms": s, "end_ms": e}


def test_cue_shaping_and_exports():
    words = [_w("Who", 0, 300), _w("goes", 300, 600), _w("there?", 600, 900), _w("A", 1500, 1600),
             _w("friend", 1600, 2000), _w("of", 2000, 2100), _w("the", 2100, 2200), _w("forest.", 2200, 2800)]
    cues = words_to_cues(words, max_chars=84, max_s=6)
    assert [c["text"] for c in cues] == ["Who goes there?", "A friend of the forest."]
    assert (cues[1]["start_ms"], cues[1]["end_ms"]) == (1500, 2800)
    assert len(words_to_cues(words, max_chars=10)) > 2
    srt = to_srt(cues)
    assert srt.startswith("1\n00:00:00,000 --> 00:00:00,900\nWho goes there?\n") and "\n2\n00:00:01,500" in srt
    assert to_vtt(cues).startswith("WEBVTT\n\n00:00:00.000 --> 00:00:00.900\n")
    assert strip_emphasis("Hello, *brave* knight.") == "Hello, brave knight."
    # The aligner returns bare words; the transcript's punctuation goes back on, timings stay the aligner's
    bare = [_w("come", 0, 200), _w("on", 200, 400), _w("hold", 500, 800), _w("steady", 800, 1300),
            _w("if", 1500, 1600), _w("this", 1600, 1800), _w("goes", 1900, 2200)]
    fixed = restore_punctuation("Come on, hold steady. If this light goes out.", bare)
    assert [w["word"] for w in fixed] == ["Come", "on,", "hold", "steady.", "If", "this", "goes"]
    assert [c["text"] for c in words_to_cues(fixed)] == ["Come on, hold steady.", "If this goes"]
    assert fixed[3]["end_ms"] == 1300 and restore_punctuation("", bare) == bare
    items = [SimpleNamespace(text="hi", start_time=0.5, end_time=1.0)]
    assert _items_to_words(items, 3.0) == [_w("hi", 500, 1000)]                # seconds
    items = [SimpleNamespace(text="hi", start_time=500, end_time=1000)]
    assert _items_to_words(items, 3.0) == [_w("hi", 500, 1000)]                # already milliseconds


def _sync(test_engine):
    return Session(create_engine(str(test_engine.url).replace("+aiosqlite", "")))


async def _tools(db_session, env, tmp_path, monkeypatch, skip=()):
    from backend.audio_registry import AUDIO_TOOL_PACK, seed_audio_registry
    from backend.config import get_settings

    root = tmp_path / "audio_models"
    for spec in AUDIO_TOOL_PACK:
        if spec["machine_key"] not in skip and spec["folder"]:
            (root / spec["folder"]).mkdir(parents=True, exist_ok=True)
            (root / spec["folder"] / "weights.bin").write_bytes(b"x")
    monkeypatch.setattr(get_settings(), "AUDIO_MODEL_ROOT", str(root))
    counts = await seed_audio_registry(db_session, env.admin.id)
    await db_session.commit()
    return counts


def fake_factory(calls: list):
    class ASR:
        def __init__(self, d, **kw):
            calls.append(("asr", d, kw))

        def transcribe(self, wav, language=None, duration=None):
            calls.append(("transcribe", wav, language))
            return Transcript(text="Who goes there? A friend.", language="en",
                              words=[_w("Who", 0, 200), _w("goes", 200, 400), _w("there?", 400, 700)],
                              aligned_by="whisper_word_timestamps")

        def unload(self):
            pass

    class Aligner:
        def __init__(self, d, **kw):
            calls.append(("aligner", d))

        def align(self, wav, text, language, duration=None):
            calls.append(("align", text, language))
            return [_w("Who", 100, 300), _w("goes", 300, 500), _w("there?", 500, 900), _w("A", 1200, 1300),
                    _w("friend.", 1300, 1800)]

        def unload(self):
            pass

    class TTS:
        def __init__(self, d, **kw):
            calls.append(("tts", d))
            self.model = object()

        @property
        def sample_rate(self):
            if self.model is None:  # like the real engine: nothing to read after unload
                raise AttributeError("'NoneType' object has no attribute 'tts_model'")
            return 48000

        def generate(self, text, voice=None):
            calls.append(("generate", text, voice))
            return 0.2 * np.sin(np.linspace(0, 2 * np.pi * 440, 48000))

        def unload(self):
            self.model = None

    class Masker:
        def __init__(self, d, **kw):
            calls.append(("segmenter", d))

        def mask(self, image, text, points, box):
            calls.append(("mask", text))
            m = np.zeros((2, 36, 64), dtype=np.float32)
            m[1, 10:20, 10:30] = 1
            return m, np.array([0.2, 0.9])

        def unload(self):
            pass

    def factory(kind, model_dir, **kw):
        return {"whisper": ASR, "qwen3_asr": ASR, "aligner": Aligner, "tts": TTS, "segmenter": Masker}[kind](
            model_dir, **kw)
    return factory


@pytest.mark.asyncio
async def test_transcription_flow(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch, dispatched):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    speech = tmp_path / "speech.m4a"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=3", str(speech)],
                   check=True)
    aid = await _asset(db_session, env.pid, speech, kind="audio", subtype="tts", mime="audio/mp4")
    url = f"/api/projects/{env.pid}/captions"

    resp = await client.post(f"{url}/transcribe", json={"asset_id": aid})
    assert resp.status_code == 409 and _err(resp) == "missing_model_piece"
    missing = {m["machine_key"] for m in resp.json()["detail"]["detail"]["missing_pieces"]}
    assert missing == {"whisper_large_v3_turbo", "qwen3_forced_aligner_0_6b"}

    assert (await _tools(db_session, env, tmp_path, monkeypatch))["active"] == 6  # + kokoro_82m (trailer VO)
    resp = await client.post(f"{url}/transcribe", json={"asset_id": aid, "offset_ms": 10000, "language": "en"})
    assert resp.status_code == 202, resp.text
    track_id = resp.json()["track_id"]
    sent = dispatched[-1]
    assert (sent["task"], sent["queue"]) == ("audio.transcribe", "gpu_audio")
    calls: list = []
    with _sync(test_engine) as s:
        out = execute_transcription(s, *sent["args"], engine_factory=fake_factory(calls))
    assert out["status"] == "done" and out["cues"] == 2
    assert [c[0] for c in calls] == ["asr", "transcribe", "aligner", "align"]  # aligner timing replaces Whisper's

    cues = (await client.get(f"{url}/{track_id}/cues")).json()["items"]
    assert [(c["text"], c["start_ms"], c["end_ms"]) for c in cues] == [("Who goes there?", 10100, 10900),
                                                                      ("A friend.", 11200, 11800)]
    assert cues[0]["words"][0] == _w("Who", 10100, 10300)
    resp = await client.patch(f"{url}/cues/{cues[1]['id']}", json={"text": "A friend of the forest."})
    assert resp.status_code == 200 and resp.json()["text"] == "A friend of the forest."
    assert (await client.patch(f"{url}/cues/{cues[1]['id']}", json={"end_ms": 1})).status_code == 422
    srt = await client.get(f"{url}/{track_id}/export", params={"format": "srt"})
    assert srt.status_code == 200 and "00:00:11,200 --> 00:00:11,800\nA friend of the forest." in srt.text
    track = await db_session.get(Track, track_id)
    assert track.type == "caption"

    act_as_creative = __import__("backend.tests.conftest", fromlist=["act_as"]).act_as
    act_as_creative(env.creative)
    resp = await client.post(f"{url}/transcribe", json={"asset_id": aid})
    assert resp.status_code == 403 and _err(resp) == "insufficient_role"


@pytest.mark.asyncio
async def test_narration_and_masks(client, db_session, test_engine, h3_profile, tmp_path, monkeypatch, dispatched):
    env = await _setup(client, db_session, h3_profile, tmp_path, monkeypatch)
    await _tools(db_session, env, tmp_path, monkeypatch, skip=("sam3_1",))
    voice = tmp_path / "voice.m4a"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=200:duration=20", str(voice)],
                   check=True)
    vid = await _asset(db_session, env.pid, voice, kind="audio", subtype="tts", mime="audio/mp4")
    a_track = Track(timeline_id=env.tl_id, type="audio", name="Dialogue", order=2)
    db_session.add(a_track)
    await db_session.commit()
    clip = AudioClip(track_id=a_track.id, start_ms=0, end_ms=1000, order=0, subtype="tts", params={})
    db_session.add(clip)
    await db_session.commit()

    resp = await client.post(f"/api/projects/{env.pid}/audioclips/{clip.id}/narrate",
                             json={"text": "Hello, *brave* knight.", "voice_asset_id": vid, "takes": 2})
    assert resp.status_code == 202, resp.text
    calls: list = []
    with _sync(test_engine) as s:
        out = execute_narration(s, *dispatched[-1]["args"], engine_factory=fake_factory(calls))
    assert out["status"] == "done" and len(out["assets"]) == 2
    gen = [c for c in calls if c[0] == "generate"]
    assert len(gen) == 2 and gen[0][1] == "Hello, *brave* knight." and gen[0][2].endswith("voice_16k.wav")
    await db_session.refresh(clip)
    assert clip.output_asset_id == out["assets"][0] and clip.params["takes"] == out["assets"]
    take = await db_session.get(Asset, out["assets"][1])
    assert (take.subtype, take.mime_type, take.duration_ms) == ("dialogue", "audio/wav", 1000)

    # SAM 3.1 is gated: refused before queueing with the license step
    img = await _asset(db_session, env.pid, _png(tmp_path / "frame.png"))
    resp = await client.post(f"/api/projects/{env.pid}/masks", json={"asset_id": img, "text": "the knight"})
    assert resp.status_code == 409 and "gated" in resp.json()["detail"]["detail"]["missing_pieces"][0]["reason"]
    await _tools(db_session, env, tmp_path, monkeypatch)
    resp = await client.post(f"/api/projects/{env.pid}/masks", json={"asset_id": img, "text": "the knight"})
    assert resp.status_code == 202, resp.text
    with _sync(test_engine) as s:
        out = execute_segmentation(s, *dispatched[-1]["args"], engine_factory=fake_factory(calls))
    assert out["status"] == "done"
    mask = await db_session.get(Asset, out["assets"][0])
    from PIL import Image

    arr = np.asarray(Image.open(mask.storage_path))
    assert (mask.subtype, mask.width, mask.height) == ("controlnet_frame", 64, 36) and arr[15, 20] == 255

    # Weights that disappear after queueing fail the job honestly
    import shutil

    from backend.config import get_settings
    shutil.rmtree(f"{get_settings().AUDIO_MODEL_ROOT}/VoxCPM2")
    await client.post(f"/api/projects/{env.pid}/audioclips/{clip.id}/narrate", json={"text": "Again."})
    with _sync(test_engine) as s:
        out = execute_narration(s, *dispatched[-1]["args"], engine_factory=fake_factory(calls))
    assert out == {"status": "failed", "error_code": "missing_model_piece"}
    job = (await db_session.execute(select(Job).where(Job.type == "dialogue_generation")
                                    .order_by(Job.queued_at.desc()))).scalars().first()
    await db_session.refresh(job)
    assert job.error_code == "missing_model_piece"
