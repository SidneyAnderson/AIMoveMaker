# Save and load, asset library, incremental re-render (December 7, 2026)

Owner request (Sidney, December 7, 2026): "the app needs to have a save and load function so we can pickup where we
left off. Saving includes all the output files and keeps them as assets to be used in the flow, such as key frames
or base images for inpainting. So once you have a complete video, I should be able to load it back into the app and
make incremental changes where I want to and render the video again."

## Asset library

Every generated or uploaded file is an `assets` row. Migration `f6c2a8d4e1b7` adds `version`, `parent_asset_id`,
`lineage` (job, job type, operation, model, seed, prompt, input assets with roles, parent, input hash),
`thumbnail_path`, `label`, `origin` (generated / uploaded), `entity_type` / `entity_id` (the keyframe, shot or audio
clip the file is a version of) and `input_hash`.

- Stills, i2i, inpaint and outpaint record lineage in the image worker (the inpaint/outpaint base is the parent).
- Shot renders record lineage, the input hash and the full shot inputs in the H3 worker.
- Uploads are version 1 with origin `uploaded`. Files on audio clips (VO takes, music, SFX) are versions of the clip.
- Older files, and paths that do not record lineage (exports, audio jobs), get a lineage rebuilt from their job the
  first time the library lists them (`lineage.reconstructed = true`).
- Thumbnails are made on first request (Pillow for images, one ffmpeg frame for video).

API: `GET /api/projects/{id}/asset-library` (filters `type`, `subtype`, `entity_type`, `entity_id`, `q`,
`latest_only`), `GET .../{asset}/lineage` (ancestors, children, versions), `GET .../{asset}/thumbnail`,
`PATCH .../{asset}` (label), `POST .../{asset}/use` with a slot: `keyframe_still`, `shot_first_frame`,
`shot_last_frame`, `shot_source`, `shot_reference`, `shot_output` (revert a shot to that version; its recorded inputs
come back too) or `audio_clip`. The inpaint/outpaint base is picked in the Canvas Editor ("Pick base from library").

UI: **Files and versions** (`/projects/{id}/files`, linked from the sidebar and the timeline): Shots and re-render,
Asset library, Save and load.

## Save and load

Projects are saved on the server as they are edited. The app reopens the last project page on a fresh start, and
the Projects page offers Resume.

**Bundle format, schema_version 1** (`<title>.aimm.zip`):

- `manifest.json`: `format` = `aimm-project-bundle`, `schema_version` = 1, `exported_at`, `app.alembic_revision`,
  `project_id`, `tables` (every column of every row the project owns), `files` (`asset_id`, `path`, `sha256`,
  `size`), `missing_files`, `external_refs`.
- `assets/<asset_id><ext>`: every asset file, stored uncompressed.

Tables are found from the schema: a table is bundled when it has a `project_id` or a required foreign key to a
bundled table. Today: projects, storyboards, keyframes, timelines, tracks, video_clips, audio_clips, caption_cues,
assets, jobs, batches, characters (plus global characters a shot names), character_loras, text_overlays (callouts)
and project_mix. Not bundled: users, snapshots, notifications, members, handoffs, prompt history and the model, LoRA
and workflow-profile registries. Registry references are recorded by key (machine_key, name, profile_key) and matched
on import; model weights and LoRA files are never in a bundle.

Import gives every row a new id (a bundle can be loaded next to its source), rewrites every reference (foreign keys
and ids inside JSON: character_ids, reference_asset_ids, VO takes, lineage inputs), re-hashes recorded shot inputs
with the new ids so shots stay fresh, writes files under `STORAGE_BASE_PATH/assets/<new project id>/` and checks each
SHA-256. It runs in a savepoint: a bad bundle leaves no rows or files behind. Exporting the imported project gives the
same tables and files once the id map is applied (tested).

Safety: only `manifest.json` and flat `assets/<safe name>` entries (no absolute paths, `..`, backslashes, drive
letters, directories, symlinks or duplicates); files are streamed to paths the app computes, never `extractall`;
limits `BUNDLE_MAX_BYTES` (64 GiB, checked while the upload streams and on the total uncompressed size),
`BUNDLE_MAX_ENTRIES` (50,000), `BUNDLE_MAX_MANIFEST_BYTES` (64 MiB) and `BUNDLE_MAX_COMPRESSION_RATIO` (200 per
entry over 1 MiB). Unknown `format` is `bundle_invalid`; an unknown `schema_version` is `unsupported_bundle_schema`
("This bundle uses schema_version N; this Movie Maker reads schema_version 1").

API: `GET /api/projects/{id}/bundle`, `POST /api/projects/import` (multipart `file`, optional `title`),
`POST /api/projects/{id}/save-as` (`title`).

## Incremental re-render

`shot_inputs()` collects everything that changes what the generator makes for a shot: prompt, negative and
structured prompt, RefMods, seed, characters (with each character's keeper LoRA, trigger, strength and portrait),
first/last frame, source and reference assets, the linked keyframe's current still, LoRA stack, model, operation,
length (end - start, not position), frames, fps, steps, cfg, motion, shifts, edit range, ControlNet, the
continuation parent's output, shot params (minus bookkeeping keys) and the project's family, variant and canvas. The
input hash is SHA-256 of that as canonical JSON. A successful render stores the hash and inputs on the clip
(`rendered_input_hash`, `rendered_inputs`) and on the output asset.

Shot states: `unrendered` (no output), `rendering`, `stale` (hash differs, or the continuation parent was re-rendered,
or a withdrawn size; `reasons` lists the changed fields), `fresh`. Shots rendered before this change have no hash and
count as fresh until their next render.

`POST /api/projects/{id}/rerender` (`resolution`, `fps`, `export_format`, optional `shot_ids`, `include_unrendered`,
`dry_run`) queues an H3 job only for stale (and unrendered) shots, reuses every other clip's output asset, then
re-assembles the export once the shot jobs are done (`rerender.finalize` Celery task; `GET .../rerender` also
advances the plan). A shot linked to a keyframe picks up the keyframe's new still (an inpaint) before it renders.
With nothing stale it only re-assembles. Old versions stay in the library; `use` with `shot_output` reverts.

## Export slot trim

H3 frame counts round up to valid lengths, so a rendered clip can run a few frames past its timeline slot. Export
assembly now cuts each clip at `end_ms - start_ms` (`backend/finishing.py: clip_play_seconds`), so later shots, VO and
callouts stay on their marks. A clip shorter than its slot plays to its end.

## Limits

- Bundles are built in the request (fine for a local single-user app; a very large project takes a while).
- Thumbnails load as plain `<img>` URLs, which needs single-user mode (the default) or a cookie; multi-user token mode
  shows a placeholder.
- The re-render reuses the timeline render settings it is given; the RelayVSR export upscale is not part of the
  incremental path (use Render on the timeline for that).
- A bundle loads on the same app version (schema_version 1); columns it does not know are ignored, missing columns
  take their defaults.
