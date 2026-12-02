PRODUCT REQUIREMENTS DOCUMENT ADDENDUM
AI Movie Maker
Movie Maker Layers: H3-Only Amendment

| Field | Value |
|---|---|
| Version | 1.5. Amends Addendum v1.4, which amends PRD v1.0 |
| Status | Specification for the v1.5 build. Phase 0 complete; Phase 1 in progress |
| Date | December 2, 2026 |
| Changelog | v1.5 (December 2, 2026): The owner dropped LTX-2.5 and Wan 2.2 / Wan Animate 2 / Bernini-R from the program on November 29, 2026 ("H3 is providing the best video out among the models") and confirmed on December 2, 2026 ("we are dropping ltx and wan"). MiniMax H3 is the only core video family. Phase 0 results settle the H3 runtime, the Ref2VA gate, the three H3 base variants, and the run-time LoRA budget. Delivery estimate revised (Section B9). |
| Classification | Independent Project. Confidential |
| Intended Reader | AI Build Agent + Engineering Team |
| Base document | `PRD/addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.4.md` |
| Evidence | `phase0/results/minimax_h3.json`, `phase0/results/h3_ref2va.json`, `phase0/README.md` (MiniMax H3 results section), merged in AIMoveMaker PR #3 |

---

# Section B0: How to Read This Amendment

This amendment is a delta. Addendum v1.4 stays the base build contract. Where a requirement below changes, removes, or adds to a v1.4 requirement, this amendment wins for that requirement only. Every v1.4 requirement not named here stays in force, read with "MiniMax H3" as the only video family. Precedence: v1.5 > v1.4 > v1.3 > v1.2 > v1.1 > PRD v1.0, for the rows each one changes.

Conventions (MUST, MUST NOT, SHOULD, MAY, TBD, estimate) are unchanged from v1.4 Section A0.1.

Items marked **Owner decision pending** are defaults chosen by the build agent so Phase 1 can proceed. The owner MAY change them; the build MUST keep them easy to change (one enum, one setting, or one seed row).

---

# Section B1: One Core Video Family

B1-01. MiniMax H3 (`minimax_h3`) is the only core video family. LTX-2.5 (`ltx_2_5`) and Wan / Bernini (`wan_bernini`) are removed from the product. This replaces v1.4 A0.2 item 2 and PROFILE-01 for the list of families.

B1-02. `Project.core_video_model` keeps its column and its immutability rules (PROFILE-01, PROFILE-02, PROFILE-05). Its enum has one value, `minimax_h3`. The column stays so a future family can be added by an amendment without a data model change.

B1-03. The `FamilyAdapter` protocol and the `CoreOperation` enum (v1.4 Section A19, BUILD_GUIDE Phase 1) stay. Phase 1 ships one adapter, `MiniMaxH3Adapter`.

B1-04. The five core operations (`generate_shot`, `continue_shot`, `edit_shot`, `keep_consistent`, `restore_refine`) and the rule that internal route names never reach Creative or Viewer payloads (CORE-01 to CORE-07) are unchanged.

B1-05. Removed requirements (they no longer apply and MUST NOT be built):

| v1.4 requirement or item | Status in v1.5 |
|---|---|
| `ltx_2_5_default` and `wan_bernini_default` workflow profiles (A5.2) | Removed. Only `h3_*` profiles ship (Section B3) |
| Celery queues `gpu_ltx`, `gpu_wan` (QUEUE-01, A4.7) | Removed. Queues are `gpu_h3`, `gpu_audio`, `import_cpu`, plus the four v1 priority queues |
| Virtualenvs `.venvs/ltx`, `.venvs/wan`, `.venvs/bernini` (INSTALL-01, Phase 5) | Removed. Engine venvs are `.venvs/h3`, `.venvs/audio`, `.venvs/import` |
| GEN-LTX-01, GEN-LTX-02, GEN-WAN-01 to GEN-WAN-03, CORE-09, CORE-10 | Removed |
| Phase 0 gates `ltx_ic_lora` and `bernini_r` (A19.2, R10) | Removed. Their result files stay in `phase0/results` as history only |
| LTX and Wan columns of the A19.2 routing matrix | Removed. The H3 column stays, updated in Section B4 |
| A11.3 backfill of historical projects to `ltx_2_5` | Replaced by B2-04 |
| v1 WAN 2.2 Vast.ai warning above 28 GB (OUTPUT-04) | Removed with Wan. The general v1 VRAM profiler and Vast.ai gate stay |
| `architecture` values `ltxv`, `wan` for new registrations (A6.3.1) | MUST NOT be used for new video rows. Existing v1 rows keep their values and are marked inactive (B2-05) |

B1-06. The v1 LTX and WAN pipelines in `backend/pipelines/video.py` stay in the codebase until Phase 3 replaces video generation with the H3 adapter. They MUST NOT be offered for new projects. Phase 3 removes them.

# Section B2: Data Model Changes

B2-01. `WorkflowProfile.core_video_model`, `ModelRegistry.core_video_model`, `LoRARegistry.core_video_model`: enum value `minimax_h3` only.

B2-02. New field `Project.h3_base_variant enum(turbo4, turbo8, quality)`, required for new projects, default `turbo4`. It picks which converted base checkpoint pair (FL2VA and Ref2VA) the H3 adapter loads (Section B5). The owner asked for the three variants "as three options in the UI to pick during a movie setup as only one will be used at a time."

B2-03. **Owner decision (December 2, 2026): yes.** An Admin MAY change `h3_base_variant` after creation. It is the same video family, so this is not a family switch and does not violate PROFILE-03. Each job records the variant it ran in `route_trace.base_variant`, so earlier shots stay traceable. If the owner wants the variant fixed at creation, make PATCH reject it with `core_model_immutable`.

B2-04. Backfill for projects created before Phase 1 (replaces A11.3): existing projects get `core_video_model = NULL` and `workflow_profile_id = NULL`. A project with a null family is "unassigned." It keeps its storyboard, timeline, and assets. Video generation on it is refused with HTTP 409 `core_model_required` until an Admin assigns `minimax_h3` and a profile once, through `POST /projects/{id}/assign-core-model`. That one assignment (null to a value) is allowed; every later change is refused with `core_model_immutable`. The migration MUST NOT silently assign `minimax_h3` (v1.4 A11.3 rule kept).

B2-05. Existing v1 `ModelRegistry` rows whose `architecture` is `ltxv` or `wan` stay in the table for history and are set `is_active=false` by the Phase 1 migration. Rows are not deleted.

B2-06. New `ModelRegistry` fields for H3 artifacts, in addition to v1.4 A6.3.1 and A18.4: `machine_key string UNIQUE nullable` (from A18.4), `h3_partition enum(fl2va, ref2va) nullable` for generator rows, `h3_base_variant enum(turbo4, turbo8, quality) nullable` for generator rows, `peak_vram_gb float nullable`, `load_time_sec float nullable`, `fits_target_vram bool` (default false, A18.4), `phase0_result string nullable` (file name of the result the measurements came from).

# Section B3: Workflow Profile

B3-01. One shipped profile: `h3_default`, `core_video_model=minimax_h3`, `frame_count_rule=series_17n_plus_5`, `legal_fps=[24]`, `hides_cfg_scale=true`, `joint_audio=true`, `native_audio_hz=32000`, video shift 12.0 and audio shift 3.0 in `scheduler_schema`.

B3-02. `legal_resolutions` for `h3_default` contains the measured native target `1024x576` (stage `native`) with `is_verified=true` for that tuple only, from Phase 0: 1024x576, 124 frames (17n+5 with n=7), 24 fps, with audio. Other resolutions and frame counts stay allowed by the 17n+5 rule but are unverified (OUTPUT-04): the UI SHOULD label them unverified and preflight MUST warn that their VRAM fit was not measured.

B3-03. Phase 0 showed that the 17n+5 series renders correctly at n=7. The Phase 2 GPU QA run (December 2, 2026) found that the Diffusers MiniMax-H3 pipeline itself refuses clips shorter than 5 seconds or longer than 15 seconds at 24 fps: frame counts, rounded up to the 17n+5 series, must lie between 124 and 345. `h3_default` records this range in `custom_frame_rule` and the validator enforces it (`profile_limit_violation`). Within the range, only 124 frames is measured for VRAM.

# Section B4: H3 Routing (replaces the v1.4 A19.2 matrix)

Phase 0 gate `h3_ref2va` has `status=pass` (`phase0/results/h3_ref2va.json`, Ref2VA peak 27.53 GB on the MiniMax 4-step base). Ref2VA routes are therefore native.

| Core operation | Route | Notes |
|---|---|---|
| `generate_shot` (text) | Native: FL2VA `t2va` on the `transformer` partition | Peak 24.62 GB, all three base variants |
| `generate_shot` (keyframe) | Native: FL2VA `fl2va` | Same checkpoint as text |
| `continue_shot` | Native: Ref2VA `ref2va` on `transformer_ref` | Fallback if the gate later fails: FL2VA from the last frame, ffmpeg concat (v1.4 A19.2) |
| `edit_shot` | Native: Ref2VA video editing | Fallback: FL2VA re-render of the span, ffmpeg splice |
| `keep_consistent` | Native: Ref2VA reference conditioning | Fallback: FL2VA with one reference as first frame |
| `restore_refine` | Fallback only: ffmpeg, RIFE, registered spatial upscaler | Context-IR and Regenerate-2K are not in the open release (unchanged) |

B4-01. The adapter reads gate status from `phase0/results/h3_ref2va.json` at startup (or from the registry seed that copied it). A missing file or a status other than `pass` selects the fallback and records `route_trace.native=false` (CORE-12, unchanged).

B4-02. Ref2VA and FL2VA load different partitions and different checkpoints. CORE-08 (Ref2VA MUST NOT share a process started as the FL2VA variant) applies to SGLang services. On the Diffusers runtime the worker MAY hold one partition at a time and swap between them under the GPU mutex. The swap MUST release every component's weights explicitly; dropping the pipeline alone left the FL2VA weights on the card and the Ref2VA load ran out of memory (Phase 3 GPU QA, December 2, 2026).

B4-03. Continuation overlap (amends v1.4 CONT-01, measured December 2, 2026). The Diffusers Ref2VA encoder reads a reference video at 2 fps and merges sampled frames in pairs, so it refuses a reference shorter than 13 frames at 24 fps. The legal overlaps are therefore 22, 39 and 56 frames; the default is 22. A 5-frame overlap returns HTTP 422 `profile_limit_violation`. Measured with a 22-frame overlap: peak 26.37 GB, and the continuation's first frame matches the source's last frame (mean pixel difference 9.3 against 4.3 between consecutive source frames, 27.7 against the first overlap frame), so Ref2VA continues after the overlap rather than replaying it. The new clip therefore starts at the source's end and nothing is trimmed (CONT-02).

B4-04. Measured Ref2VA peaks with media references (Phase 3 GPU QA, 1024x576, 124 frames, `turbo4`, no user LoRAs): Keep consistent with one reference image 27.80 GB; Edit shot with a 2-second source span as `<Video 1>` 28.67 GB, about 0.1 GB under the 28.8 GB line. Longer video references and video references combined with user LoRAs are unmeasured; preflight warns `profile_unverified` for them. Stage-1 previews at 768x448 (0.34 MP) peaked at 24.48 GB on FL2VA.

# Section B5: H3 Runtime and Base Variants (resolves v1.4 A0.3 and R3 for H3)

B5-01. Runtime: Diffusers ≥ 0.40 `ModularPipeline` (workflows `t2va` and `ref2va`) with NVIDIA ModelOpt NVFP4 weights-only checkpoints for the text encoder and each transformer partition. This is the measured default on the RTX 5090. SGLang Diffusion was not measured and stays an optional runtime (GEN-H3-01 otherwise unchanged).

B5-02. Conversion: `phase0/modelopt_convert.py` is the reference for the Phase 2 importer. H3 AdaLN projections MUST be quantized together with the rest of the transformer (keeping them bf16 gave a 37.5 GB checkpoint instead of 18.8 GB). Modules H3 keeps in fp32 (`proj_in`, `audio_proj_in`, `time_embedder`, `proj_out`, `audio_proj_out`, `rope`) MUST stay fp32.

B5-03. Base variants. Each variant is a converted checkpoint pair (FL2VA and Ref2VA) with MiniMax's own turbo LoRA merged before quantizing:

| `h3_base_variant` | Turbo LoRA merged before quantizing | Default steps | FL2VA peak | Ref2VA peak |
|---|---|---|---|---|
| `turbo4` (default) | MiniMax FL2V 4-step / Ref2V 4-step | 4 | 24.62 GB | 27.53 GB |
| `turbo8` | MiniMax FL2V 8-step / Ref2V 8-step | 8 | 24.62 GB | 27.53 GB |
| `quality` | none | 20 | 24.62 GB | 27.54 GB |

The owner picked MiniMax's turbo LoRAs over LightX2V's after side-by-side clips on December 1, 2026. LightX2V merges are not shipped.

B5-04. Turbo is part of the base checkpoint, not a run-time LoRA slot. A turbo LoRA attached at run time on an NVFP4 base did not fit (31.35 GB). v1.4 LORA-03 (Seed Hunter Stage 1+2 Turbo slot) and LORA-06 (Turbo off during continuation) are amended: the Turbo slot is replaced by `h3_base_variant`. **Owner decision (December 2, 2026): offer both.** Each continuation request chooses the project's variant or the `quality` base with Turbo off (`quality_base`, `H3_CONTINUE_QUALITY_STEPS` steps, default 12). `H3_CONTINUE_QUALITY_BASE` sets the default when a request does not choose. A continuation that runs on a turbo variant shows `lora_continuation_warning` in preflight (Seed Hunter v3 runs continuation with Turbo off).

B5-05. Render sequence (required for the measured fit): the text encoder runs alone and its weights are released; the diffusion transformer waits in system RAM during that stage and returns to the GPU for denoising. With the transformer on the card, the Ref2VA encode peaked at 31.65 GB.

B5-06. A warm worker SHOULD keep the transformer partition loaded between shots of the same project and variant. Load time measured at 117 to 224 seconds per cold load.

# Section B6: Run-Time User LoRAs (amends v1.4 Section A7)

B6-01. User LoRAs attach at run time on the converted NVFP4 base through Diffusers `MiniMaxH3LoraLoaderMixin`. ComfyUI format (`diffusion_model.*`) and kohya format (`lora_unet_*`) both loaded in Phase 0 without key conversion. LORA-07 is amended: those formats MAY skip conversion after key inspection confirms every target maps to an H3 module.

B6-02. The LoRA output MUST be added in place (accumulate `scale * (x A^T) B^T` into the base output with `addmm_`). PEFT's default `result + B(A(x)) * scale` creates full-size temporaries (about 3 GB per H3 feed-forward layer at 1024x576x124) and pushed Ref2VA with two LoRAs to 31.11 GB. Reference implementation: `--lora-inplace` in `phase0/vram_fit.py`.

B6-03. `max_lora_stack_size` for H3 generator rows is 3 user LoRAs. Measured with the in-place add, 1024x576x124, 4 steps:

| Stack | FL2VA | Ref2VA |
|---|---|---|
| none | 24.62 GB | 27.53 GB |
| 1 user LoRA (rank 16) | 24.79 GB | not measured |
| 2 user LoRAs (ranks 16 and 1) | not measured | 27.71 GB |
| 3 user LoRAs (ranks 32, 16, 32) | 25.48 GB | 28.40 GB |

B6-04. Ref2VA is the binding case: three rank-32 LoRAs leave about 0.4 GB under the 28.8 GB line. Preflight MUST include a VRAM budget check that counts the LoRA stack. A stack, resolution, or frame count beyond a measured row MUST produce a `profile_unverified` warning, and the profiler MAY block it when its estimate exceeds the line.

B6-05. LoRAs that target AdaLN layers: SGLang rejects LoRAs that modify `adaln_proj`; Phase 0 tested no such LoRA on Diffusers. Behavior stays TBD (v1.4 LORA-08 unchanged).

B6-06. Combined LoRA strength above roughly 1.0 to 1.5 was reported by hosting services to break motion; this is not measured here. The strength warnings in LORA-05 stay warnings.

# Section B7: Queues, Virtualenvs, Installer

B7-01. Celery queues (replaces the QUEUE-01 table): `gpu_h3` (`.venvs/h3`), `gpu_audio` (`.venvs/audio`), `import_cpu` (`.venvs/import`), plus `high`, `medium`, `default`, `low`. The GPU mutex rules (QUEUE-03, QUEUE-04) are unchanged.

B7-02. The A4.7 acceptance criterion on running workers reads: Redis (native `redis-server`, inside WSL 2 on a Windows host) and Celery workers for `gpu_h3`, `gpu_audio`, and `import_cpu` are running, and no Redis container is required.

B7-03. INSTALL-01 engine venvs: `h3`, `audio`, `import`. The Phase 5 installer no longer creates `.venvs/bernini`.

# Section B8: Image Layer

B8-01. The keyframe image layer (v1.4 Section A18) is unchanged by this amendment. Phase 0 image results stay in `phase0/results` and are consumed under the existing AGENTS.md rules.

# Section B9: Delivery Plan (amends v1.4 Section A16)

Phase 0 is complete (November 28 to December 1, 2026). Removing two families shortens Phases 2, 3, and 5. Figures are engineering estimates, not commitments.

| Phase | v1.4 estimate | v1.5 estimate | Change |
|---|---|---|---|
| 0 | 6 to 9 days | done | Measured on the owner's RTX 5090 |
| 1 | 6 to 8 days | 5 to 7 days | One family, one profile, two fewer queues |
| 2 | 7 to 10 days | 6 to 9 days | Converter for H3 only; ModelOpt path proven |
| 3 | 14 to 18 days | 8 to 11 days | One adapter instead of three |
| 4 | 6 to 9 days | 6 to 9 days | Unchanged |
| 5 | 10 to 13 days | 8 to 11 days | No Bernini venv, no LTX/Wan workers |
| **Remaining (1 to 5)** | | **33 to 47 days (estimate)** | |

# Section B10: Acceptance Criteria Added or Changed

- GIVEN an Admin on the project creation form WHEN they list core video models THEN only `minimax_h3` is offered.
- GIVEN a POST `/projects` with `core_video_model='ltx_2_5'` or `'wan_bernini'` WHEN the API validates it THEN it returns HTTP 422 (unknown enum value) AND no project row is inserted.
- GIVEN a project created before Phase 1 WHEN the migration runs THEN its `core_video_model` is null AND an Engineer generate request returns HTTP 409 `core_model_required`.
- GIVEN an unassigned project WHEN an Admin calls `POST /projects/{id}/assign-core-model` with `minimax_h3` and `h3_default` THEN the project is assigned AND a second call returns HTTP 409 `core_model_immutable`.
- GIVEN a new H3 project WHEN it is created without `h3_base_variant` THEN the variant is `turbo4`.
- GIVEN `phase0/results/h3_ref2va.json` with `status=pass` WHEN an Engineer runs Continue shot THEN `route_trace.tool_id` names Ref2VA AND `route_trace.native` is true.
- GIVEN an H3 clip with four user LoRAs WHEN the API validates the stack THEN it returns HTTP 422 naming the stack limit of 3.
- GIVEN a running production install WHEN an operator lists Celery queues THEN `gpu_ltx` and `gpu_wan` are not declared.

---

End of Amendment

AI Movie Maker PRD Addendum v1.5. H3-Only Amendment. December 2, 2026

This amendment changes Addendum v1.4 only where stated. All other v1.4 and PRD v1.0 requirements remain in force.
