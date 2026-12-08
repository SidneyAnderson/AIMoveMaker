PRODUCT REQUIREMENTS DOCUMENT ADDENDUM
AI Movie Maker
Movie Maker Layers: H3-Only Amendment

| Field | Value |
|---|---|
| Version | 1.5. Amends Addendum v1.4, which amends PRD v1.0 |
| Status | In force. Phases 0 to 5 are built and merged (December 2, 2026). Amended by v1.6 for the rows it names. Last amended December 8, 2026 |
| Date | December 2, 2026; amended December 4 and December 8, 2026 |
| Changelog | v1.5 (December 2, 2026): The owner dropped LTX-2.5 and Wan 2.2 / Wan Animate 2 / Bernini-R from the program on November 29, 2026 ("H3 is providing the best video out among the models") and confirmed on December 2, 2026 ("we are dropping ltx and wan"). MiniMax H3 is the only core video family. Phase 0 results settle the H3 runtime, the Ref2VA gate, the three H3 base variants, and the run-time LoRA budget. Delivery estimate revised (Section B9). Section B11 (added December 2, 2026): the owner asked for an upscaler in the workflow; RelayVSR X2 is the registered spatial upscaler, measured at 2K, 4K, and tiled 8K. Section B12 (added December 2, 2026): the owner's rule for paid cloud connections and what the first live Vast.ai runs showed. December 6, 2026: Section B9 records delivery. The v1.4 and v1.5 estimate columns stay as history, an Actual column lists each phase as done with its merge date and pull request, and no phases remain. December 8, 2026: B7-05 records the start script behavior built on December 4 (a running copy is left alone; `--stop`), and Section B13 records Admin access and account protection built the same day (PR #20). Both were written on December 6 on a branch that was never merged and are added here unchanged. |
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

B2-04. Backfill for projects created before Phase 1 (replaces A11.3): existing projects get `core_video_model = NULL` and `workflow_profile_id = NULL`. A project with a null family is "unassigned." It keeps its storyboard, timeline, and assets. Video generation on it is refused with HTTP 409 `core_model_required` until an Admin assigns `minimax_h3` and a profile once, through `POST /projects/{id}/assign-core-model`. That one assignment (null to a value) is allowed; every later change is refused with `core_model_immutable`. The migration MUST NOT silently assign `minimax_h3` (v1.4 A11.3 rule kept). Owner decision (December 2, 2026): confirmed as written. Old projects are not assigned automatically ("backwards compatability is not necessary").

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

B7-04. First clean install (owner's PC, December 2 to 4, 2026). `scripts/install.sh --skip-apt --env-root ~/aimm-env` ran end to end in 22 minutes without root (Redis 7.4.12 and the system packages were already in place): the app venv, the four engine venvs, the LightX2V and SAM 3 sources at their pinned commits, the frontend build, the migrations, and the seed (9 H3 rows, 4 image models, and the audio, mask, and upscaler tools active). The environments total about 40 GB.

What it found, all fixed in the installer:

| Finding | Fix |
|---|---|
| The app venv got torch 2.15.0+cu132 as a dependency, because the v1 `requirements.txt` leaves PyTorch out; the API aborted at startup on the first CUDA query | `requirements/app.txt` pins torch 2.11.0+cu128, and hardware detection asks PyTorch about CUDA in a child process first |
| An install root on a Windows drive (`/mnt/...`) makes Python environments slow to start | `--env-root DIR` keeps `venv`, `.venvs`, and `.vendor` on the Linux filesystem and links them in |
| SAM 3 was not installed, and a venv made from `requirements/audio.txt` lacked iopath, timm, and ftfy | The installer installs SAM 3 from source at the verified commit; the packages are pinned |
| `start.sh` did not create `logs/`, and restarted the API on every file change | `logs/` is created; `./start.sh --api` runs without auto-reload and is the mode for real use |
| Tests would have used the installed database once `.env` pointed at it | The test setup forces a temporary database and storage before any backend module loads |

Real jobs then ran in the new environments on the RTX 5090, each through the app's task body (December 4, 2026; single runs):

| Environment | Job | Result |
|---|---|---|
| `.venvs/h3` | Generate one 124-frame 1024x576 shot (turbo4) | Done in 363 s, model load 132 s, peak 24.62 GB |
| `.venvs/upscale` (from the `gpu_h3` path) | Stage-2 to 1600x900 with RelayVSR | Done in 156 s (first run in this environment) |
| `.venvs/audio` | Captions with Whisper, Whisper plus Qwen3 ForcedAligner, and Qwen3-ASR | Done, cues match the spoken lines |
| `.venvs/audio` | Narration with VoxCPM2, two cloned takes | Done, and the takes transcribe back to the script |
| `.venvs/audio` | SAM 3.1 masks: text, all matches, box | Done, scores 0.92, 0.89, and 0.93; an absent object returns `mask_empty` |

The peak for the H3 shot is the same 24.62 GB as in the development environment.

B7-05. Start script (December 4, 2026, found on the owner's first real start). `./start.sh` and `./start.sh --api` leave a copy of the app that is already running alone: the script says so, prints the address, and starts nothing. When the port is held by another program the script says so and starts nothing. `./start.sh --stop` stops a running copy (API and workers), wherever it was started from. After a start, the script's summary leads with the address to open in the browser.

# Section B8: Image Layer

B8-01. The keyframe image layer (v1.4 Section A18) is unchanged by this amendment. Phase 0 image results stay in `phase0/results` and are consumed under the existing AGENTS.md rules.

# Section B9: Delivery Plan (amends v1.4 Section A16)

Phases 0 to 5 are built and merged. The v1.4 and v1.5 columns are the planning estimates, kept as history. They were engineering estimates, not commitments. Removing two families shortened the v1.5 estimates for Phases 2, 3, and 5; those columns for Phases 1 to 5 summed to 33 to 47 days (estimate). The Actual column is the merge on `main` (`git log --first-parent main`). Phase 0 was measured on the owner's RTX 5090 from November 28 to December 1, 2026.

| Phase | v1.4 estimate | v1.5 estimate | Change | Actual |
|---|---|---|---|---|
| 0 | 6 to 9 days | done | Measured on the owner's RTX 5090 | Done. Merged December 1, 2026 (pull request #3) |
| 1 | 6 to 8 days | 5 to 7 days | One family, one profile, two fewer queues | Done. Merged December 1, 2026 (pull request #4) |
| 2 | 7 to 10 days | 6 to 9 days | Converter for H3 only; ModelOpt path proven | Done. Merged December 2, 2026 (pull request #5) |
| 3 | 14 to 18 days | 8 to 11 days | One adapter instead of three | Done. Merged December 2, 2026 (pull request #6) |
| 4 | 6 to 9 days | 6 to 9 days | Unchanged | Done. Merged December 2, 2026 (pull requests #7 and #9) |
| 5 | 10 to 13 days | 8 to 11 days | No Bernini venv, no LTX/Wan workers | Done. Merged December 2, 2026 (pull request #8) |

No phases remain. Follow-on work after the phase merges is in pull requests #10 to #20 (#10 to #16 merged December 2, 2026; #17 to #20 merged December 4, 2026).

# Section B10: Acceptance Criteria Added or Changed

- GIVEN an Admin on the project creation form WHEN they list core video models THEN only `minimax_h3` is offered.
- GIVEN a POST `/projects` with `core_video_model='ltx_2_5'` or `'wan_bernini'` WHEN the API validates it THEN it returns HTTP 422 (unknown enum value) AND no project row is inserted.
- GIVEN a project created before Phase 1 WHEN the migration runs THEN its `core_video_model` is null AND an Engineer generate request returns HTTP 409 `core_model_required`.
- GIVEN an unassigned project WHEN an Admin calls `POST /projects/{id}/assign-core-model` with `minimax_h3` and `h3_default` THEN the project is assigned AND a second call returns HTTP 409 `core_model_immutable`.
- GIVEN a new H3 project WHEN it is created without `h3_base_variant` THEN the variant is `turbo4`.
- GIVEN `phase0/results/h3_ref2va.json` with `status=pass` WHEN an Engineer runs Continue shot THEN `route_trace.tool_id` names Ref2VA AND `route_trace.native` is true.
- GIVEN an H3 clip with four user LoRAs WHEN the API validates the stack THEN it returns HTTP 422 naming the stack limit of 3.
- GIVEN a running production install WHEN an operator lists Celery queues THEN `gpu_ltx` and `gpu_wan` are not declared.

# Section B11: Spatial Upscaler (RelayVSR X2)

Added December 2, 2026 at the owner's request ("We need an upscaler as part of the workflow"; "test at 4k and 8k resolution"). It fills the registered-upscaler slot of v1.4 EDIT-05 and the spatial route of PREVIEW-05. It is not a second video family and it does not change the project lock.

B11-01. The registered spatial upscaler is RelayVSR X2 (`lightx2v/RelayVSR_X2`, Apache-2.0, about 10 GB: `wan_x2.safetensors` and `flash_x2.safetensors`), the native 2x model its authors recommend for MiniMax H3 output. Registry row `relayvsr_x2`, role `upscaler`. The weights live in `UPSCALER_MODEL_DIR`; the app does not download them.

B11-02. Runtime: LightX2V's own PyTorch runner (`python -m lightx2v.infer --model_cls relayvsr_x2 --task sr`), from source at a pinned commit, in its own venv (`.venvs/upscale`, `requirements/upscale.txt`), started as a subprocess of the `gpu_h3` worker under the GPU mutex. The ComfyUI repack of these weights (`Comfy-Org/RelayVSR`) MUST NOT be used: no ComfyUI runtime (v1.4 A0.2 item 3). The H3 model MUST leave the card before the upscaler starts.

B11-03. Measured on the RTX 5090 on December 2, 2026 (124 frames, GPU memory of the upscaler process; single runs, not benchmarks):

| Input | Output | Memory | Processing |
|---|---|---|---|
| 1024x576 | 2048x1152 | about 17.2 GB | 16 s |
| 2048x1152 | 4096x2304 | about 25.8 GB | 19 s |
| 4096x2304 in one piece | 8192x4608 | more than 31 GB, does not fit | none |
| 4096x2304 as 3x3 tiles of 1472x896 | 8192x4608 | about 19.1 GB per tile | about 63 s per tile |

Each pass also pays a model load and warmup of about 45 to 110 s. Stitching and encoding the 8K result took 134 s.

B11-04. Planning rule that follows from B11-03: each pass is 2x. A pass runs in one piece when its input is at most 2048x1152 and in overlapping tiles (at most 1536x896 each, at least 128 pixels of overlap, linear blend across the overlaps) above that. At most three passes (8x). The largest output is 7680x4320. The final frame is resized to the exact target, H.264 up to 4096 wide and HEVC above. 4K from a 1024x576 shot is two passes in one piece; 8K is three passes with the third in nine tiles.

B11-05. Routes. Spatial upscale (EDIT-05, `POST .../videoclips/{id}/spatial-upscale`) uses RelayVSR when it is installed and plans the passes before queueing; a target it cannot reach returns HTTP 422 `profile_limit_violation`. Stage-2 (PREVIEW-05) uses RelayVSR when it is installed and no longer needs the lanczos acknowledgement; the H3 3D latent upscaler stays not ported (PREVIEW-08). When RelayVSR is not installed, or the request names `lanczos`, the ffmpeg lanczos resize runs and the job's route trace labels it as the fallback with the reason.

B11-06. Look (owner judges quality): edges come out crisp and surfaces smooth, with faint halos on hard edges. A 2x pass sharpens what is there and does not invent texture, so chained passes look progressively smoother. No seams were visible in the tiled 8K sample. Owner decision (December 2, 2026): RelayVSR stays the app's upscaler ("Add it the application to upscale").

B11-07. Installer: `scripts/install.sh` creates `.venvs/upscale` and clones LightX2V at the pinned commit into `.vendor/LightX2V` (`--skip-upscaler` leaves both out). INSTALL-01 engine venvs are now `h3`, `audio`, `import`, `upscale`.

B11-08. Through the app's own job path (`gpu_h3` task body, real model, December 2, 2026, one 124-frame 1024x576 H3 shot with audio; wall time includes every model load; single runs):

| Request | Passes | Output | Wall time | Card peak |
|---|---|---|---|---|
| Stage-2 | 1 | 1600x900, H.264, audio kept | 64 s | 18.3 GB |
| Spatial upscale to 2160 | 2 | 3840x2160, H.264, audio kept | 141 s | 26.9 GB |
| Spatial upscale to 4320 | 3, the third in 9 tiles | 7680x4320, HEVC, audio kept | 906 s (about 15 min) | 27.0 GB |

The card peak is the whole card as `nvidia-smi` reports it, including about 1.1 GB used by the desktop. The 8K figure is with the tiles blended, resized, and encoded once; an earlier run that encoded the stitched frame a second time took 950 s. A full-resolution crop where four tiles meet showed no seam.

B11-09. Export upscale (added December 2, 2026 at the owner's request: "proceed where upscaling is an option"). `POST /projects/{id}/render` takes `upscale`: `none` (default: each clip is scaled to the export size with a plain resize, as before) or `relayvsr`. With `relayvsr` the timeline is rendered at the project's own height (at the export's aspect ratio) with every grade and transition, and the finished video is upscaled to the export size by RelayVSR. The job runs in the `gpu_h3` worker (task `h3.render_timeline_upscaled`): the CPU render happens first, then the GPU mutex is taken and the warm H3 model is unloaded before RelayVSR starts. The render's own audio stream is carried over untouched (EDIT-07). The request is refused with HTTP 422 `profile_limit_violation` when the export is not larger than the project, and with HTTP 409 `missing_model_piece` when RelayVSR is not installed. The Timeline's export controls offer the size and the upscaler, and enable RelayVSR only when it applies.

Run for real on December 2, 2026, through the service, a Celery worker on `gpu_h3`, and the Redis GPU mutex: a two-shot, 10.3 second timeline (248 frames) with a blur transition, 1024x576 project, exported at 3840x2160. The job took 213 s (render at the project size 2 s, two RelayVSR passes 211 s with their model loads). The export is H.264 3840x2160, 248 frames, with the render's AAC 48 kHz stereo audio; the intermediate files were removed and the mutex was released. A single run, not a benchmark. The 4K pass needs about 26 GB on the card (B11-03), so other GPU use on the machine has to stay under about 6 GB while it runs; with less room the job fails with `insufficient_vram`.

Acceptance criteria:

- GIVEN a 1024x576 project with RelayVSR installed WHEN an Engineer exports at 3840x2160 with `upscale='relayvsr'` THEN the job is queued on `gpu_h3` AND the export is 3840x2160 with the render's audio AND `route_trace.upscale.rendered_at` is `1024x576`.
- GIVEN the same project WHEN the export size is 1024x576 with `upscale='relayvsr'` THEN the API returns HTTP 422 `profile_limit_violation`.
- GIVEN a rendered 1024x576 shot and RelayVSR installed WHEN an Engineer requests a spatial upscale to 2160 THEN the plan is two passes with one tile each AND the output is 3840x2160 AND `route_trace.metrics.upscale.tool` is `relayvsr_x2`.
- GIVEN the same shot WHEN the target is 4320 THEN the plan is three passes with the third in nine tiles AND the output is 7680x4320.
- GIVEN a 640x360 shot WHEN the target is 4320 THEN the API returns HTTP 422 `profile_limit_violation` AND no job is queued.
- GIVEN RelayVSR is not installed WHEN an Engineer requests Stage-2 without the lanczos acknowledgement THEN the API returns HTTP 409 `missing_model_piece` naming the upscaler.
- GIVEN any spatial upscale request with `model_id='lanczos'` WHEN the job runs THEN `route_trace.metrics.upscale.tool` is `ffmpeg_lanczos` AND `fallback_reason` says lanczos was requested.

# Section B12: Paid Cloud Connections (Vast.ai)

Added December 2, 2026. It amends the v1 Vast.ai burst (v1 Sections 6.4 and 9.5) with an owner rule and with what the first live runs showed.

B12-01. Owner rule (December 2, 2026): "remember to destroy any VM environments or it will charge me storage fees", "The user needs to know when connected to paid online services (vast. Ai is the only one for now) and the system needs to know how to terminate a paid connection so the usage minutes do not charge anymore." Every paid connection MUST be visible in the app while it exists, MUST be terminable from the app, and MUST NOT outlive the job that opened it.

B12-02. How Vast.ai bills (docs.vast.ai, read December 2, 2026): GPU time per second while the instance is running; storage per second for as long as the instance exists in any state, including stopped; bandwidth per byte in both directions; from prepaid credit. Only destroying an instance ends its charges, so the app never stops an instance: it destroys it. The rate an instance bills is the offer's hourly rate plus storage for the rented disk (seen live: an offer listed at $0.621 per hour billed $0.724 per hour with a 120 GB disk), so offers and estimates MUST show the rate with disk.

B12-03. Lifecycle. Every instance the app creates carries the label `aimm-<job id prefix>`. The job destroys its instance when it ends, however it ends, and then lists the account to confirm the instance is gone (`destroyed: true` in the job's route trace only when that check passes). Cancelling a cloud job destroys its instance. At startup the app destroys any instance with its label that no queued or running job owns. Each job has a spend cap (`VASTAI_MAX_USD_PER_JOB`, default 10): every remote step is cut off when the cap would be reached, and the instance is destroyed.

B12-04. Visibility and control. `GET /integrations/paid-connections` lists every instance on the account with its rate, minutes, and estimated cost so far. The app shell shows a banner on every screen while one exists ("Paid service connected: Vast.ai"), with a Terminate now button per instance (`POST /integrations/vastai/instances/{id}/terminate`, Admin or the job's owner). `POST /integrations/vastai/reap` (Admin) destroys instances no job owns.

B12-05. What travels for an H3 shot. The instance fetches the VAEs, tokenizer, and configs from Hugging Face with an allow-list of the top-level Diffusers pieces (35 files, about 11 GB; the repository is about 500 GB and also holds `FL2VA/` and `Ref2VA/` folders that MUST NOT be fetched). The app uploads only the route's NVFP4 generator checkpoint and the NVFP4 text encoder (about 40 GB). The bf16 transformer and text-encoder weights never travel.

B12-06. Hosts. Offers are limited to the measured GPU (RTX 5090), verified hosts, reliability of at least 0.98, enough disk, and a download speed of at least 500 Mbps. A running instance may take minutes to open SSH: the app waits up to `VASTAI_SSH_WAIT_S` (default 300 s), tries the direct address and then Vast's proxy, and repairs the owner and mode of root's SSH key file from the instance's start script. A host that never opens SSH fails the job with `vastai_instance_failed` and a message to pick another offer; the app does not move to a different offer by itself, because the user approved one offer and one estimate.

B12-07. Live attempts on December 2, 2026 (owner-approved test: one verified US or Canada RTX 5090 at up to $0.70 per hour with disk, spend cap $10). Each attempt ended with the instance destroyed and the account listing none.

| Attempt | What happened | Cost | Change that followed |
|---|---|---|---|
| 1 | The host never finished pulling the image in 15 minutes | $0.00 | Start window raised to 40 minutes (GPU time is not billed while loading) |
| 2 | `pip` refused to install into the image's system Python (PEP 668) | $0.01 | The install is allowed explicitly on the disposable instance |
| 3 | The download on the instance ignored its excludes and fetched the bf16 weights | $0.20 | One flag per pattern |
| 4 | SSH refused 40 seconds after the instance reported running | $0.01 | SSH readiness wait |
| 5 | The host could not resolve DNS, so its own SSH setup never finished | $0.06 | Proxy fallback, minimum download speed for offers |
| 6 | SSH refused the key: bad owner or mode on root's key file | $0.07 | Per-instance key attach made a fallback (it was not the cause) |
| 7 | Same refusal; ended from the app with Terminate now | about $0.04 | The start script repairs the key file |
| 8 | SSH accepted at once; the download then fetched the `FL2VA/` folder | $0.08 | Allow-list, checked against the repository's full file list and with a CLI dry run |
| 9 | The host spent 40 minutes pulling the image and never started | about $0.01 (storage) | Storage cost is recorded when an instance never starts |
| 10 | Another host: 20 minutes pulling the image, never started | about $0.01 (storage) | Default image changed to Vast.ai's own base image (B12-08) |
| 11 | Every setup step passed and the shot rendered; writing the result line failed on a Decimal value (the job's cost estimate) and the render was lost | $0.56 | Rows are plain JSON values; the result writer cannot fail on a value type; the test and the local rehearsal now use the live path's own job and serializer |
| 12 | Completed | $0.67 | n/a |

Total for the twelve attempts: about $1.73 of the $10 cap.

B12-08. Instance image. The default is `vastai/base-image:cuda-12.9-mini-py311-2026-11-20` (2.5 GB, Python 3.11 in `/venv/main`); Vast.ai's documentation says the layers of its base images are cached on many hosts. The `pytorch/pytorch` runtime image (about 8 GB) took more than 20 to 40 minutes to pull on three hosts, which never started. The H3 requirements install torch on the instance (about 3 to 4 minutes with the other packages).

B12-09. The completed live run (attempt 12, December 2, 2026): one verified RTX 5090 in Michigan, US, $0.621 per hour listed and $0.687 per hour billed with an 80 GB disk. One 124-frame 1024x576 H3 shot with audio, turbo4 base, text prompt.

| Step | Time |
|---|---|
| Instance created to first SSH command | about 1 min |
| Packages and import check on the instance | 225 s |
| VAEs, tokenizer, and configs from Hugging Face on the instance (11 GB) | 98 s |
| Upload of the NVFP4 text encoder and generator from the owner's PC (40.6 GB) | about 2,590 s (about 43 min, about 16 MB per second) |
| Load and render on the instance | 495 s (model load 41 s) |
| Download of the result (1.7 MB) | 4 s |
| Whole job, create to destroyed | 58 min |

Peak reserved GPU memory on the instance was 24.62 GB, the same as the local run of this route. The job cost $0.67 against an estimate of $1.52, and the instance was destroyed and verified gone. The upload is about three quarters of the wall time and of the cost, so a burst pays off only for work the local GPU cannot do in that time; keeping the uploaded checkpoints for a following job on the same instance is a possible later optimization (TBD, not built).

Acceptance criteria:

- GIVEN a cloud job that fails at any step WHEN it ends THEN its instance is destroyed AND the account lists no instance with the job's label.
- GIVEN an instance exists on the account WHEN any user opens the app THEN the banner names the service, the instance, its hourly rate with disk, its minutes, and the estimated cost so far.
- GIVEN the banner WHEN an Admin or the job's owner presses Terminate now and confirms THEN the instance is destroyed AND the job is cancelled with `vastai_terminated`.
- GIVEN the spend cap is reached WHEN the next remote step would start THEN the job fails with `vastai_budget_exceeded` AND the instance is destroyed.
- GIVEN the MiniMax-H3 repository WHEN the instance's download patterns are applied to its full file list THEN no file under `FL2VA/` or `Ref2VA/` and no bf16 weight is selected.


# Section B13: Admin Access and Accounts (as built)

Added December 6, 2026 to record what was built on December 4, 2026. The owner found on his first real login that an Admin was shown "You have viewer access to this project" and could not add keyframes or render. No requirement changes here: v1 PRD 2.3 already says "Admin always has full access" and that an Admin MAY force any state transition, and v1 PRD 2.4.6 already says Admin accounts are not deactivated from the UI. This section states how the build meets them. The four personas and the state machine are unchanged, and there is no `solo_creator` bypass.

B13-01. Admin on a project. A global Admin acts as `admin` on every project, whether or not the account is in the project's member list. Admin has edit access on the Storyboard and the Timeline in every phase. Everyone else acts in the role assigned on the project, or as Viewer: the Creative edits the Storyboard in `creative_active` only, and the Engineer edits the Timeline in `eng_active` and `pending_return` only.

B13-02. Moving a project between phases. The Admin's phase banner has a phase selector that sends `PATCH /api/projects/{id}` with `state`. An Admin may set any phase that exists; a state that does not exist returns HTTP 422. Other roles still move the project only through the transitions of the state machine (handoff and return).

B13-03. Accounts (`PATCH /api/users/{id}`, Admin only).

| Request | Result |
|---|---|
| `is_active=false` for an account that is, or would stay, Admin | HTTP 400 `admin_not_deactivatable`. Change the role to user first |
| `global_role='user'` for the only active Admin | HTTP 400 `last_admin`. Make another account Admin first |
| A `global_role` other than `admin` or `user` | HTTP 422 `invalid_role` |

The Admin panel matches: an Admin row shows no Deactivate button, and the role control of the only active Admin is disabled with the reason in its tooltip. Role changes and Deactivate previously sent PUT to an endpoint that takes PATCH and always failed; they now work, and a refusal shows the server's message.

Acceptance criteria:

- GIVEN a global Admin who is not a member of a project in `eng_active` WHEN they open its Storyboard THEN they can add, edit, and generate keyframes.
- GIVEN an Admin WHEN they set a project's phase to `completed` from `draft` THEN the project is in `completed`. GIVEN a state name that does not exist THEN the API returns HTTP 422 AND the project is unchanged.
- GIVEN one active Admin WHEN that account's role is changed to user THEN the API returns HTTP 400 `last_admin`.
- GIVEN an Admin account WHEN a request sets `is_active=false` THEN the API returns HTTP 400 `admin_not_deactivatable`.

Since December 7, 2026 single-user local mode is the default (`MM_SINGLE_USER=true`, owner decision): every request runs as one built-in local Admin, so this section applies as written when `MM_SINGLE_USER=false` restores the multi-user login.

---

End of Amendment

AI Movie Maker PRD Addendum v1.5. H3-Only Amendment. December 2, 2026

This amendment changes Addendum v1.4 only where stated. All other v1.4 and PRD v1.0 requirements remain in force.
