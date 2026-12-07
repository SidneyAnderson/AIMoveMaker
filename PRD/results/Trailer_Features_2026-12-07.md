# Trailer features (HH NaughtyList), 2026-12-07

Everything the app needed to build the HH NaughtyList trailer end to end, without ComfyUI. UI: **Timeline → Trailer tools** (`/projects/:id/trailer`). API prefix: `/api/projects/{pid}/trailer`.

## 1. Audio tracks (VO, music, SFX)
- `POST audio/upload` (multipart: file, kind=vo|music|sfx, start_ms, gain_db, fade_in_ms, fade_out_ms, trim_in_ms, optional clip_id to attach a recording to a script VO line). `PATCH`/`DELETE audio/{id}`, `GET audio`.
- VO is stored as AudioClip subtype `tts` with `params.kind="vo"` (no enum migration).
- Export mix (`backend/finishing.py`): per clip atrim → afade in/out → volume → ducking → adelay, then amix with the shot audio.
- `GET/PATCH mix`: shot (clip) audio gain/mute, music duck under VO (`music_duck_db`, default -10 dB).
- Limits: no waveform display; ducking is a gain step in VO windows (not sidechain compression).

## 2. Timed text callouts and titles
- `text_overlays` table; CRUD at `overlays`, PNG preview at `overlays/{id}/preview.png`.
- Pillow draws each overlay to a transparent PNG (font: DejaVu/Liberation/Noto, or `MM_OVERLAY_FONT`), ffmpeg overlays it with alpha fades between start and end. Burned into the final export after any upscale.
- Positions: top, upper_third, center, lower_third, bottom, corners, custom x/y. Limits: one static style per overlay, no animated motion.

## 3. Script importer (preview, then confirm)
- `POST script/preview` then `POST script/import` with the same sources. Several files at once; a file can be marked `as_beat` (e.g. `exterior_dive_sequence.md` as Beat 0) with a beat offset.
- Beats from headings, BEAT banners, `**Beat N —` paragraphs; laid end to end in beat-number order (Beat 0 allowed, any total length; nothing is capped at 60 s).
- Creates keyframes (FLUX still prompts), shots (FL2VA, legal H3 frame counts 124–345 on the 17n+5 series; long shots split at 14,375 ms), draft callouts (TITLE CARD/END CARD/SUPER) and VO lines (cue sheet > labelled lines > inline mentions; conflicts are warned).
- Real pack check: six_beats + VO bible + dive as Beat 0 → beats 0–6, 70 s, 11 VO lines, 1 title card.

## 4. Large-group fallback
- More than 6 pictures (characters + still) → explicit `h3.fl2va` from the approved group still. `route_trace.route_chosen="large_group_fl2va"` with characters, picture limit and portraits not sent. Missing still → `group_still_required`.
- Shot editor shows a note; `multi_character_route="fl2va"` still works; an Engineer `ref2va_multi_override` with the gate off still refuses (reference_limit).

## 5. Local TTS
- Kokoro-82M (hexgrad/Kokoro-82M, **Apache-2.0**), selectable preset voices (e.g. `bm_george`, `bm_lewis`), GPU or CPU chosen by the staged-memory planner. Weights under `AUDIO_MODEL_ROOT/Kokoro-82M` (config.json, kokoro-v1_0.pth, voices/*.pt); install `requirements/tts-kokoro.txt` with `--no-deps` into the audio venv plus `en_core_web_sm`.
- VoxCPM2 (Apache-2.0) remains available for voice cloning.
- `GET vo/engines`, `POST vo/generate` (line ids or all unrendered). Runs on the `gpu_audio` queue; the clip's end is set from the rendered audio length.
