# AI Movie Maker: Phase 4 Follow-on Note v1.0

**Date:** December 2, 2026
**Applies to:** PRD Addendum v1.4 Section A16 Phase 4, as amended by v1.5 (MiniMax H3 only)
**Status:** Build contract for Phase 4. Written by the build agent because A16 requires the Prompt IDE and ASR field schemas to be fixed in a short note before Phase 4 starts. Items marked **owner review** are engineering choices Sid may change; items marked **TBD** stay behind capability flags.

Where this note and v1.4 or v1.5 disagree, v1.5 and v1.4 win; this note only fills gaps they leave open.

---

## N1. Structured H3 Prompt (PROMPT)

The six section names come from the Seed Hunter v3 workflow (`MovieMaker_Plan.md`, structured prompt row). H3 itself takes one text prompt; the sections are a writing aid that renders to that text.

N1-01. `structured_prompt_json` on `keyframes` and `video_clips` (JSON, nullable). Version 1 schema:

| Field | Type | Rule |
|---|---|---|
| `version` | int | Always 1 |
| `subject_definitions` | list of `{tag, text}` | `tag` is `Subject 1`, `Subject 2`, ... in order; at most 9 |
| `summary` | string | Required, at most 600 characters |
| `retention_analysis` | string | Optional, at most 1200 characters |
| `detailed_description` | string | Required, at most 4000 characters; may use `[Shot N]` and `<d>[Language: text]` tags |
| `overall_soundscape` | string | Optional, at most 800 characters |
| `non_diegetic_music` | string | Optional, at most 400 characters |

N1-02. Dual buffer: `structured_prompt_draft_json` (same schema, nullable) holds the scratch buffer. Only the committed buffer (`structured_prompt_json`) feeds generation. `POST .../structured-prompt/commit` copies the draft over the committed buffer after validation.

N1-03. Validation (HTTP 422 `prompt_invalid`, with `detail.problems`):
- `summary` and `detailed_description` are present and within length.
- `[Shot N]` tags count up from 1 without gaps.
- Every `<d>[` opens a dialogue tag of the form `<d>[Language: text]` with a closing `]`.
- Every `<Subject i>`, `<Picture i>`, `<Video k>`, `<Audio j>` mentioned in any field has a matching subject definition or reference slot.

N1-04. Rendering. When a clip has a committed structured prompt, the worker sends `render_h3_prompt()` output to H3 instead of `positive_prompt`. The layout is one paragraph per non-empty section in schema order, each opened by its section name and a colon, with subject definitions written as `<Subject i>: text`. **Owner review:** the layout is configurable (`H3_STRUCTURED_PROMPT_LAYOUT`); its effect on H3 output quality is unmeasured.

## N2. RefMods

N2-01. `refmods_json` on `keyframes` and `video_clips`: an ordered list of `{slot, asset_id, weight}`. `slot` is `Picture i` or `Audio j`. `weight` is 0.0 to 1.0, default 1.0. Images feed `reference_asset_ids` in slot order; the first `Audio` slot is the shot's voice reference.

N2-02. Weighted RefMods need a Diffusers port of the ComfyUI `MiniMaxH3RefModsLoader` / `Apply` nodes (v1.4 R6). Until `H3_REFMODS_AVAILABLE` is true, a generate request whose RefMods carry a weight other than 1.0 fails with HTTP 409 `capability_unavailable`. Weights of 1.0 run as ordinary Ref2VA references. Nothing applies a weight silently.

## N3. Scene-Plan Expansion

N3-01. `POST /api/prompts/expand-scene-plan`, body `{project_id, brief, structured_prompt?, shot_count?}`. The server calls an OpenAI-compatible chat endpoint (`LLM_BASE_URL`, `LLM_MODEL`, optional secret `LLM_API_KEY`; a local `llama-server` works) and asks for JSON in the N1-01 schema.

N3-02. The response is `{proposal, problems, diff}`: the proposal validated against N1-03 (problems listed, not raised) and a per-field diff against `structured_prompt` when one was sent. Nothing is saved; the client writes the proposal into the draft buffer.

N3-03. Errors: 503 `llm_unavailable` when `LLM_BASE_URL` is unset or the endpoint fails; 502 `llm_bad_output` when the reply is not JSON in the schema after one retry. The API key never appears in logs or responses.

N3-04. Renderers are profile specific. v1.5 has one profile (`h3_default`), so only the H3 renderer exists.

## N4. LoRA Slots and Compatibility (LORA-03 to LORA-05)

N4-01. Each `lora_stack` entry gains `slot`: `stage12` (default), `upscale`, or `vocal`.

| Slot | Applied to |
|---|---|
| `stage12` | Generate, Stage-1 previews, continue, edit, keep consistent |
| `upscale` | Stage-2 only. While Stage-2 is the spatial fallback, these LoRAs do not run, and preflight says so |
| `vocal` | Dialogue takes (N6) only |

An `upscale` LoRA applied to previews or continuation needs `override: true` on the entry, and preflight warns (LORA-03).

N4-02. The H3 limit of 3 user LoRAs (v1.5 B6-03) counts the LoRAs that run in one render, so the `stage12` entries.

N4-03. `GET /api/projects/{id}/videoclips/{vid}/lora-check` returns the compatibility warnings for the clip's stack. The same list is in preflight `lora_warnings`. Codes:
- `lora_partition_mismatch`: the LoRA targets `fl2va` or `ref2va` and the route uses the other.
- `lora_compatibility_note`: a note on the LoRA or on the fine-tune checkpoint.
- `lora_strength_warning`: the weight is above the LoRA's `recommended_weight`, or the summed weight of the `stage12` entries is above 1.5 (B6-06, an unmeasured hosting-service report).
- `lora_slot_unused`: an `upscale` LoRA while Stage-2 is the spatial fallback.

Warnings never change a weight (LORA-05).

## N5. Captions (ASR and Forced Alignment)

N5-01. `tracks.type` gains `caption`. New table `caption_cues`:

| Field | Type | Notes |
|---|---|---|
| id | uuid | |
| track_id | FK tracks | A caption track |
| start_ms, end_ms | int | Timeline time |
| text | text | One subtitle cue |
| words_json | json | `[{word, start_ms, end_ms}]` from the aligner; empty without it |
| language | string | ISO 639-1 when known |
| source_asset_id | FK assets | The audio or video the cue came from |
| job_id | FK jobs nullable | |
| created_at, updated_at | timestamps | |

N5-02. `POST /api/projects/{id}/captions/transcribe`, body `{asset_id, track_id?, offset_ms?, language?, engine?: "whisper" | "qwen3_asr", align?: bool}`. It creates a `caption` job on `gpu_audio`. Defaults: engine `whisper`, align true. Cues land on `track_id`, or on a new caption track. `offset_ms` places them on the timeline. Returns 202 with the job.

N5-03. `GET /api/projects/{id}/captions/{track_id}/export?format=srt|vtt` returns the track as SubRip or WebVTT. `PATCH /api/projects/{id}/captions/cues/{cue_id}` edits text or timing.

N5-04. Engines run in the audio venv:
- Whisper: `openai/whisper-large-v3-turbo` through `transformers`.
- Qwen3-ASR: `Qwen/Qwen3-ASR-1.7B`.
- Aligner: `Qwen/Qwen3-ForcedAligner-0.6B`.

An engine whose weights are not registered fails the job with `missing_model_piece`. Registry rows use `role` `asr` or `aligner`. They are active only when their files exist; the API venv never loads them.

## N6. Narration and Dialogue Takes (VoxCPM2, GEN-H3-06)

N6-01. `POST /api/projects/{id}/audioclips/{aid}/narrate`, body `{text, voice_asset_id?, takes?: 1..3}`. It runs `openbmb/VoxCPM2` on `gpu_audio`. With a voice asset (15 to 45 s recommended) it clones that voice. Takes become audio assets (subtype `dialogue`); the first fills the clip, the rest are stored in the clip's `params.takes`. The reply is 202 with the job.

N6-02. `*word*` emphasis marks are kept in the stored script. They are stripped before synthesis unless the engine documents support for them. **TBD:** whether VoxCPM2 honours them.

N6-03. A dialogue take feeds a shot through `force_audio_asset_id` with `mux_only` (Phase 3), or through `dialogue-clone` as a Ref2VA voice reference.

## N7. SAM 3.1 Masks

N7-01. `POST /api/projects/{id}/masks`, body `{asset_id, points?: [[x, y, label]], box?: [x0, y0, x1, y1], text?}`. It runs `facebook/sam3.1` on `gpu_audio` (the non-H3 GPU queue, under the GPU mutex). The result is a PNG mask asset (subtype `controlnet_frame`, `params.mask_of`), usable as a control asset (`cn_control_asset_id`) or an inpaint mask.

N7-02. `facebook/sam3.1` is gated (manual). Until the owner accepts its license and the weights are registered, the endpoint returns 409 `missing_model_piece` with the repo id and the license step. Nothing works around the gate (AGENTS.md).

## N7A. Real-Model Results (December 2, 2026, RTX 5090, audio venv pinned in `requirements/audio.txt`)

Source: a 5.2 s H3 clip with two spoken English lines. Peaks are torch reserved memory for the audio worker.

| Tool | Result | Time | Peak |
|---|---|---|---|
| Whisper large-v3 turbo, own word timestamps | Both lines correct, 2 cues, 13 words | 9.1 s | 4.82 GB |
| Whisper plus Qwen3 ForcedAligner | Same text, aligner word timings | 35.8 s | 4.84 GB |
| Qwen3-ASR 1.7B plus Qwen3 ForcedAligner | Same text | 40.3 s | 6.04 GB |
| VoxCPM2, voice cloned from the clip, 2 takes | 48 kHz mono; take 2 transcribed back word for word, take 1 lost one word | 39.0 s | 6.54 GB |

N7A-01. The forced aligner returns bare words without punctuation. The transcript's own tokens are put back onto the aligned words (`restore_punctuation`), so cues still close at sentence ends. Without this, every sentence merged into one cue.

N7A-02. Times include loading each model from `/mnt/a`. The times are single runs, not benchmarks.

N7A-03. SAM 3.1 ran on December 2, 2026 after the owner's access was approved. On a 1024x576 frame of the same clip: the text prompt "person in a yellow raincoat" returned one mask (score 0.92); "window" returned 10 instances (best 0.89), merged with `all_matches`; a box prompt around the subject returned one mask (score 0.93); "lantern" returned nothing and the job failed with `mask_empty`. Each job took about 14 s including the model load, peak 4.45 GB.

N7A-04. SAM 3.1 specifics found in that run. The release is one merged checkpoint (`sam3.1_multiplex.pt`); the image model loads its `detector.*` weights from it. Four neck weights the image builder expects (`backbone.vision_backbone.convs.3.*`) are not in the file and keep their initial values; the job's `load_note` records this. Inference MUST run under bf16 autocast (float32 fails with a dtype mismatch). Box prompts work (`box` in pixels). Point prompts need the interactive SAM 1 task predictor and still answer `capability_unavailable`. `sam3` is installed from source and also needs `pycocotools`.

## N8. Acceptance Criteria

- GIVEN a structured prompt with `[Shot 1]` then `[Shot 3]` WHEN the client commits it THEN HTTP 422 `prompt_invalid` names the gap.
- GIVEN a committed structured prompt on a clip WHEN the worker renders THEN H3 receives `render_h3_prompt()` output, not `positive_prompt`.
- GIVEN RefMods with a weight of 0.6 and `H3_REFMODS_AVAILABLE` false WHEN the Engineer generates THEN HTTP 409 `capability_unavailable`.
- GIVEN no `LLM_BASE_URL` WHEN expand-scene-plan is called THEN HTTP 503 `llm_unavailable`. GIVEN a configured endpoint THEN the proposal follows N1-01 and nothing is saved.
- GIVEN a `ref2va` LoRA on a Generate shot WHEN lora-check runs THEN it returns `lora_partition_mismatch`, and the weight is unchanged.
- GIVEN four `stage12` LoRAs THEN HTTP 422 `profile_limit_violation`. GIVEN three `stage12` and one `upscale` THEN the stack is accepted.
- GIVEN a transcribe job on a clip with speech WHEN it finishes THEN cues land on a caption track with word timings, and `export?format=srt` returns valid SubRip.
- GIVEN unregistered ASR, VoxCPM2 or SAM weights WHEN a job needs them THEN it fails with `missing_model_piece`, without a fake result.

---

End of Note. AI Movie Maker Phase 4 Follow-on Note v1.0, December 2, 2026.
