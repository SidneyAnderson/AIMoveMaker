# Agent Instructions: AIMoveMaker Movie Maker Implementation

**Last Updated:** December 8, 2026 (v1.6 built and amended by Section C17; single-user local mode; trailer tools; LoRA library; agent handoff in `docs/AGENT_HANDOFF.md`)  
**Target:** Coding agents implementing Movie Maker layers on AI Movie Maker v1

---

## Overview

You are implementing the Movie Maker layers on top of the existing AI Movie Maker v1 application. This is a **local-first AI film studio** (single-user local mode by default since December 7, 2026; the multi-user code and its tests are kept) running on Ubuntu 22.04+ (WSL 2 on Windows hosts) with FastAPI backend, React frontend, Celery task queues, and Redis pub/sub.

**Runtime environment: WSL only.** The solution runs in WSL 2 (Ubuntu 22.04) on the owner's Windows 11 PC by design, and addendum v1.4 (INSTALL-03, amended November 27, 2026) makes WSL 2 the only Windows path. `setup.sh` and `start.sh` are bash scripts on purpose, so run them from the WSL shell. Do not build a native Windows installer, a PowerShell launcher, or a Memurai setup.

**Your role:** Build the features specified in the PRD addendum v1.4, as amended by v1.5 and v1.6, using the existing codebase as the framework. You will extend, not replace, the working v1 application.

**Build status (December 8, 2026):** Phases 0 to 5 and v1.6 are built and merged, with the follow-up work (pull requests #3 to #47). The first real film, a 70 second trailer, was made entirely in the app on December 7. The phase list below is a record, not a to-do list. New work extends this code: do not rebuild a phase, and read the v1.5 and v1.6 amendments for what was measured and decided along the way.

**Picking up work:** read [`docs/AGENT_HANDOFF.md`](docs/AGENT_HANDOFF.md) after this file. It has the deploy steps for the owner's PC, the open items and the backlog.

**H3 only (v1.5, December 2, 2026):** MiniMax H3 is the only core video family. LTX-2.5 and Wan / Wan Animate 2 / Bernini-R were dropped by the owner. Do not build LTX or Wan profiles, queues, venvs, adapters, or gates. Where this file or v1.4 still mentions them, v1.5 wins.

**FLUX stills and resolution whitelist (v1.6, December 6, 2026):** FLUX.1 Dev (`flux1_dev`, Diffusers format, Admin-acknowledged, not a default) renders character stills with the owner's FLUX LoRAs; H3 stays the only video model. Every model is offered only at the resolutions its vendor documents (v1.6 Section C6). For H3 that is the 768-short-edge canvas set (1344x768 for 16:9); 1024x576 is withdrawn and existing projects at that size are migrated to 1344x768 with old renders flagged for re-render, not silently upscaled. The three-seed Stage-1 H3 preview (768x448) is dropped. Do not add ComfyUI.

**Owner decisions of December 7 and 8, 2026 (v1.6 Section C17):** Ref2VA is the default for multi-character shots (at most 6 pictures; a larger cast uses FL2VA from a group still). Single-user local mode is the default (`MM_SINGLE_USER=true`). The importer converts ComfyUI H3 sources instead of rejecting them. Fresh installs keep models and storage in folders inside the clone.

**Owner hard rule (December 7, 2026): every artifact is made through the app.** Stills, edits, shots, audio, music, titles and exports come from app jobs or routes, so each one can be opened, changed and re-rendered in the app. If the app lacks a capability, add it to the app first. No out-of-app shortcuts.

---

## Required Reading (In Order)

Before writing any code, read these documents in this exact order:

1. **`PRD/README.md`** — Document index, version history, key features, and document relationships
2. **`PRD/addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.4.md`** — **THE AUTHORITATIVE BUILD CONTRACT**
   - This is the specification you must implement
   - Every requirement ID (PROFILE-01, LIB-02, IMPORT-05, etc.) is a contract
   - Where this conflicts with the original PRD, the addendum wins
2a. **`PRD/addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.5.md`** — **H3-only amendment to v1.4**
   - A delta: it wins over v1.4 for every requirement it names (B-numbered sections)
   - Removes LTX-2.5 and Wan / Bernini; records the Phase 0 H3 runtime, base variants (`turbo4`, `turbo8`, `quality`), Ref2VA gate pass, and the run-time LoRA budget
2b. **`PRD/addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.6.md`** — **FLUX character stills amendment to v1.5**
   - A delta: it wins over v1.5 and v1.4 for every requirement it names (C-numbered sections)
   - Adds `flux1_dev`, the Character registry, per-job LoRA adapters, the face detail pass (FLUX inpaint default; Krea 2 identity edit behind a gate), per-model resolution whitelists, the 1024x576-to-1344x768 migration, a gated multi-character Ref2VA route, and the GPU-process preflight. Owner decisions of December 6, 2026 are in v1.6 Section C13.
3. **`PRD/BUILD_GUIDE.md`** — Implementation guide with:
   - Repo map and existing patterns to copy
   - Hard rules (never break these)
   - Phase-by-phase work packages with files, migrations, endpoints, queues, tests
   - v1.4 routing layer and per-family adapters (Section A19)
4. **`PRD/UI_UX_SPEC.md`** — UI/UX specification:
   - Screen layouts, components, states, role permissions
   - ASCII wireframes and mermaid diagrams
   - Core operations only; no per-model mode toggles
5. **`PRD/MovieMaker_Plan.md`** — Gap analysis and phased plan (historical 41–58 day estimate; v1.4 supersedes it with 49–67 days, estimate)
6. **`PRD/MovieMaker_Integration_Map.md`** — File-by-file reuse/refactor/replace map

**Historical context only:**
- `PRD/prd_text.txt` and `PRD/ai_movie_maker_prd_v1.docx` — Original v1 baseline (implemented)
- `PRD/history/AIMoveMaker_PRD_Addendum_MovieMaker_v1.1.md`, `v1.2.md`, and `v1.3.md` — Previous versions

**Where conflicts exist:** v1.6 amendment > v1.5 amendment > v1.4 addendum > v1.3 addendum > v1.2 addendum > v1.1 addendum > original PRD for the specific rows changed.

---

## Hard Rules (Never Break These)

### Architecture Constraints

1. **Keep Redis + Celery + Multi-User**
   - Redis 7 pub/sub for WebSocket progress updates
   - Celery 5 queues: keep the four v1 priority queues that `backend/celery_app.py` declares today (`high`, `medium`, `default`, `low`), and add the three engine queues in Phase 1 (`gpu_h3`, `gpu_audio`, `import_cpu`). `gpu_ltx` and `gpu_wan` were removed in v1.5
   - JWT/OAuth authentication stays in the code and its tests. Single-user local mode (`MM_SINGLE_USER=true`, the default since December 7, 2026) runs every request as one built-in local Admin; `false` restores the login
   - DO NOT replace the Redis/Celery queues with single-user SQLite queues

2. **Keep the 4 Personas and Role-Gated State Machine**
   - **Personas:** Admin, Creative, Engineer, Viewer
   - **State machine:** `draft` → `creative_active` → `pending_handoff` → `eng_active` → `pending_return` → `completed`
   - See v1 Section 4 and addendum Section A3 for RBAC rules
   - Admin always has full access (v1 PRD 2.3, v1.5 Section B13): a global Admin acts as admin on every project, edits in every phase, and may set any phase. The Creative edits in `creative_active` only, the Engineer in `eng_active` and `pending_return` only
   - Admin accounts are not deactivated, and the last active Admin is never changed to user (v1.5 B13-03)
   - DO NOT add a `solo_creator` bypass (single-user mode is the built-in local Admin, not a persona bypass)

3. **One Core Video Model Per Project (Immutable)**
   - Each project locks ONE core video model at creation. Since v1.5 the only family is [`minimax_h3`](https://huggingface.co/MiniMaxAI/MiniMax-H3); the column and its lock stay so a family can be added later by amendment
   - Each H3 project also picks one base variant at setup (`h3_base_variant`: `turbo4`, `turbo8`, `quality`; v1.5 B2-02). It is the same family, so it is not a family switch
   - This choice is immutable in place
   - Migration requires cloning into a new project
   - That lock covers the whole video pipeline: generate, continue, edit, consistency, and restore/refine
   - Image keyframe models (Krea 2, Z-Image, FLUX Klein, FLUX.1 Dev, H3-Image) are a separate image layer, not a second video family. FLUX.1 Dev is only for stills of Characters with a FLUX LoRA (v1.6 C15). Every model is offered only at its whitelisted resolutions (v1.6 C6)
   - Recording a license acknowledgement for a gated image model is the owner's decision. Do it only in a throwaway test database, never on a real install
   - DO NOT allow switching a project's core model (PROFILE-03)
   - DO NOT mix video families inside one project

3a. **One User-Facing Operation Set**
   - The H3 family implements five operations: `generate_shot`, `continue_shot`, `edit_shot`, `keep_consistent`, `restore_refine` (addendum Section A19, routing in v1.5 Section B4)
   - Family tools are internal: H3 FL2VA and Ref2VA (Diffusers ModularPipeline with ModelOpt NVFP4 checkpoints, the measured default; or an SGLang service with `--model-variant ref2va`). The open release excludes Context-IR and Regenerate-2K
   - The UI shows only the five operations. Engineer/Admin may see routing in diagnostics only
   - If `phase0/results/h3_ref2va.json` is missing or not `"status": "pass"`, run the Section A19 fallback. Do not drop the operation and do not call ComfyUI. (It is `pass` as of December 1, 2026)
   - User LoRAs at run time: at most 3, added in place (v1.5 Section B6); Ref2VA is the binding VRAM case

4. **Runtime-Agnostic: Diffusers/SGLang Only**
   - Use `"diffusers>=0.40"` or `"sglang>=0.5.17"`
   - DO NOT add ComfyUI runtime or ComfyUI nodes
   - ComfyUI-packed checkpoints are converted once at import, then run via Diffusers
   - See addendum A0.2 item 3
   - The spatial upscaler is RelayVSR X2 (`lightx2v/RelayVSR_X2`), run through LightX2V's own PyTorch runner in `.venvs/upscale` as a subprocess of the `gpu_h3` worker (v1.5 Section B11). Do not use the `Comfy-Org/RelayVSR` repack. Without the weights the app falls back to a labeled ffmpeg lanczos resize

5. **Ubuntu / WSL 2 Only (No Docker for Standard Deploy)**
   - **Platform:** Ubuntu 22.04+. A Windows host runs the app inside WSL 2 only (addendum INSTALL-03)
   - **Redis:** native `redis-server` inside Ubuntu, on the 7.4 line. `scripts/install.sh` pins apt to it (`REDIS_SERIES`, default 7.4); the official source also carries Redis 8, which the pinned client libraries (redis-py 5.2.1, kombu 5.5.4) were not tested against. `scripts/install.sh --redis-only` upgrades Redis and touches nothing else
   - DO NOT build a native Windows installer, `scripts/install.ps1`, or a Memurai setup
   - DO NOT require Docker for standard deployment (v1 Section 3.4 and addendum SECRET-05)
   - Docker is explicitly forbidden for Redis installers

6. **Never Commit Secrets or Print API Keys**
   - Secrets live in `.env` (mode `0600`), never in git
   - API responses return `{"is_set": true}`, never the value
   - Logs MUST NOT contain `CIVITAI_API_KEY`, `HF_TOKEN`, etc. (v1 Section 8.4)
   - See addendum Section A4.5 for secret handling
   - A gated Hugging Face repo is not a reason to copy weights elsewhere or to share a token. See **Gated Hugging Face models** below.

6a. **Paid Cloud Connections: Visible, Terminable, Never Left Behind (owner rule, v1.5 Section B12)**
   - Vast.ai is the only paid service. It bills storage for as long as an instance exists, even when stopped, so the app never stops an instance: it destroys it, then checks the account to confirm it is gone
   - Every paid connection MUST show in the app while it exists (the banner in the app shell) and MUST be terminable from the app
   - Every job keeps its spend cap (`VASTAI_MAX_USD_PER_JOB`). DO NOT add a code path that can leave an instance on the account
   - DO NOT rent an instance in a test or a script without the owner's approval of the offer and the cost
   - Before any Hugging Face download with include or exclude patterns, check the patterns against the repository's full file list. `MiniMaxAI/MiniMax-H3` is about 500 GB and holds `FL2VA/` and `Ref2VA/` folders beside the Diffusers layout

### Implementation Discipline

7. **Stub TBD Items Behind Feature Flags**
   - Where the addendum marks something **TBD** or **estimate**, implement a stub hook or feature flag
   - DO NOT invent model capabilities, VRAM limits, or quality claims not in the spec
   - Examples of TBD items: Prompt Relay, Bernini-R-S2V, Context-IR, Regenerate-2K, pruned AdaLN math (addendum A0.3)
   - IC-LoRA, Ref2VA, and Bernini-R are gated routes with fallbacks, not features to invent or to hide

8. **Phase 0 GPU Measurements Come From Owner**
   - **YOU HAVE NO GPU** — do not fake VRAM measurements
   - Read `phase0/results/*.json` (if present) to populate `ModelRegistry.fits_target_vram` etc.
   - If results are missing, or `status` is `gated_no_access`, leave the model pending and proceed to Phase 1+
   - `gated_no_access` is not a VRAM measurement. Do not set `fits_target_vram` from it
   - DO NOT mark a model as fitting 32 GB without actual Phase 0 results whose `status` is `pass` or `fail_vram`

9. **Use Existing Patterns**
   - Copy the structure of existing routers, services, Celery tasks, models, schemas
   - See BUILD_GUIDE.md "Repository Map & Conventions" for file locations and examples
   - DO NOT introduce new frameworks or libraries unless the spec requires them

10. **Follow Acceptance Criteria**
    - Every feature section in the addendum ends with acceptance criteria in GIVEN/WHEN/THEN format
    - A feature is complete when all its criteria pass
    - Write tests that verify these criteria

## Gated Hugging Face models

Some weights will not download until the repository owner accepts the license on huggingface.co while logged into their own account. A **401**, a **403**, or `huggingface_hub.errors.GatedRepoError` means that, and only that.

- It is not a model failure.
- It is not a reason to set `fits_target_vram` to false, and not a reason to set it to true.
- Treat `phase0/results/*.json` with `"status": "gated_no_access"` the same way you treat a missing Phase 0 result: leave the model pending and wait for the owner to accept the license and re-run.
- Do not work around the gate. No alternate mirrors, no re-uploads of the weights, no copied token, no token pasted into chat, logs, or git.
- Never print or commit `HF_TOKEN` or any `hf_...` string. Phase 0 redacts tokens before it writes `errors`.

`gated_no_access` is a different status from `missing_weights` and from `fail_vram`. The JSON includes `repo_id` and a hint to run `hf auth login` or `huggingface-cli login`, accept the license on that repo's page, and retry. `vram_fit` is omitted on purpose.

These repos returned `gated: auto` from the Hugging Face API on 2026-11-27. Every other repo this kit names (MiniMax H3, MiniMax-H3-Image, Wan 2.2 I2V, Wan 2.2 T2V, Wan Animate 2, Bernini-R, Bernini-R-Diffusers, Z-Image-Turbo, FLUX.2-klein-4B, Qwen-Image-2.1, Bernini-R-S2V) returned `gated: false`.

- [Lightricks/LTX-2.5](https://huggingface.co/Lightricks/LTX-2.5)
- Creative Lab collection ([Lightricks/ltx-25-creative-lab](https://huggingface.co/collections/Lightricks/ltx-25-creative-lab)), all 15 repos:
  - [Lightricks/LTX-2.5-22b-IC-LoRA-Day-To-Night](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Day-To-Night)
  - [Lightricks/LTX-2.5-22b-IC-LoRA-Clean-Plate](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Clean-Plate)
  - [Lightricks/LTX-2.5-22b-IC-LoRA-Water-Simulation](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Water-Simulation)
  - [Lightricks/LTX-2.5-22b-IC-LoRA-Pixel-Spatial-Upscaler](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Pixel-Spatial-Upscaler)
  - [Lightricks/LTX-2.5-22b-IC-LoRA-Deblur](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Deblur)
  - [Lightricks/LTX-2.5-22b-IC-LoRA-Decompression](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Decompression)
  - [Lightricks/LTX-2.5-22b-IC-LoRA-Colorization](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Colorization)
  - [Lightricks/LTX-2.5-22b-LoRA-Cinemagraph](https://huggingface.co/Lightricks/LTX-2.5-22b-LoRA-Cinemagraph)
  - [Lightricks/LTX-2.5-22b-LoRA-Slow-Motion-Control](https://huggingface.co/Lightricks/LTX-2.5-22b-LoRA-Slow-Motion-Control)
  - [Lightricks/LTX-2.5-22b-IC-LoRA-Ingredients](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Ingredients)
  - [Lightricks/LTX-2.5-22b-IC-LoRA-SDR-To-HDR](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-SDR-To-HDR)
  - [Lightricks/LTX-2.5-22b-IC-LoRA-Layout-To-Render](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Layout-To-Render)
  - [Lightricks/LTX-2.5-22b-IC-LoRA-Refine-Details](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Refine-Details)
  - [Lightricks/LTX-2.5-22b-IC-LoRA-Restore](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Restore)
  - [Lightricks/LTX-2.5-22b-IC-LoRA-Alpha-Gen](https://huggingface.co/Lightricks/LTX-2.5-22b-IC-LoRA-Alpha-Gen)
- [krea/Krea-2-Turbo](https://huggingface.co/krea/Krea-2-Turbo)
- [krea/Krea-2-Raw](https://huggingface.co/krea/Krea-2-Raw)
- [black-forest-labs/flux-3-image-klein](https://huggingface.co/black-forest-labs/flux-3-image-klein)

---

## Repository Structure

```
AIMoveMaker/                       # Repo root (the PRD guides write this as /workspace)
├── backend/
│   ├── main.py                    # FastAPI app + lifespan + router mounting
│   ├── config.py                  # Settings (Pydantic BaseSettings)
│   ├── database.py                # SQLAlchemy async engine + Base
│   ├── dependencies.py            # JWT auth, get_current_user, require_admin
│   ├── celery_app.py              # Celery config + priority queues
│   ├── hardware_profile.py        # RTX 5090 detection, VRAM estimates
│   ├── models/                    # SQLAlchemy ORM models
│   │   ├── project.py
│   │   ├── user.py
│   │   └── ...
│   ├── schemas/                   # Pydantic request/response schemas
│   ├── routers/                   # FastAPI routers
│   │   ├── projects.py
│   │   ├── auth.py
│   │   └── ...
│   ├── services/                  # Business logic (async)
│   ├── tasks/                     # Celery tasks
│   │   ├── generation_tasks.py
│   │   └── ...
│   ├── engines/                   # H3 worker and runtime, media helpers, audio tools, RelayVSR, tiling
│   ├── pipelines/                 # Core-operation routing and adapters; v1 image pipelines
│   ├── migrations/                # Alembic migrations
│   ├── tests/                     # pytest suite (unit/, integration/)
│   └── integrations/              # External API clients (empty package in v1)
├── frontend/src/
│   ├── App.tsx                    # Main app + AppShell + routing
│   ├── stores/                    # Zustand stores
│   │   ├── authStore.ts
│   │   ├── projectStore.ts
│   │   └── ...
│   ├── components/                # React components (Shadcn/ui)
│   └── views/                     # Page-level views
│       ├── ProjectsView.tsx
│       └── ...
├── requirements/                  # app.txt (app venv), base.txt, one file per engine venv (h3, audio, import, upscale)
├── scripts/                       # install.sh (Ubuntu / WSL 2 installer), set_secret.sh
├── tests/                         # v1 phase verification scripts (run with python)
├── PRD/                           # All documentation
│   ├── README.md
│   ├── addendum/
│   │   └── AIMoveMaker_PRD_Addendum_MovieMaker_v1.4.md
│   ├── BUILD_GUIDE.md
│   ├── UI_UX_SPEC.md
│   └── ...
├── phase0/                        # Local GPU test kit (run by owner)
│   ├── README.md
│   ├── env_check.py
│   ├── vram_fit.py
│   ├── converter_check.py
│   ├── run_all.ps1 / run_all.sh
│   └── results/                   # JSON results (you read these)
├── AGENTS.md                      # This file
└── README.md                      # Project README (links to AGENTS.md)
```

---

## Phase 0 Handoff: Owner Runs GPU Tests Locally

**YOU DO NOT HAVE A GPU.** Phase 0 GPU measurements (VRAM fit checks, model loading, benchmark) are run by the repository owner (Sidney) on his local machine:

- **Hardware:** Windows 11 PC, RTX 5090 32 GB (sm_120), Intel Core Ultra 9 285K, CUDA 12.8+
- **Runtime for measurements:** WSL 2 Ubuntu 22.04 (`phase0/run_all.sh`), because that is where the app runs
- **Test kit:** `phase0/` directory (see `phase0/README.md` for instructions)
- **Results location:** `phase0/results/*.json`

### Your Workflow:

1. **Build Phase 1+ assuming Phase 0 results will arrive later:**
   - If `phase0/results/<model>.json` exists and `status` is `pass` or `fail_vram`, read it and populate:
     - `ModelRegistry.fits_target_vram` (true/false from `vram_fit` field)
     - `ModelRegistry.peak_vram_gb` (from `peak_vram_gb` field)
     - `ModelRegistry.load_time_sec` (from `load_time_sec` field)
   - If `status` is `gated_no_access`, do not read `vram_fit`. Wait for the owner.
   - If results are missing, or `status` is `gated_no_access`, default to:
     - Do not write `fits_target_vram` from that file. Leave the seed unknown (`false` only as the initial unset default, not as a measured failure)
     - `is_active = false` (models inactive until the owner accepts the license and re-runs)
     - UI shows "Phase 0 pending" or "Hugging Face license not accepted"

2. **Never fake GPU measurements:**
   - DO NOT set `fits_target_vram = true` without actual Phase 0 results
   - DO NOT guess peak VRAM or load times
   - DO NOT skip the results check and assume models fit

3. **Seed data with Phase 0 awareness:**
   - Initial registry seed has `fits_target_vram = false` for all models
   - After Phase 0 completes, re-run seed or migration to update flags from results JSON

**Result Schema:** See `phase0/results/schema.json` for the JSON format Phase 0 produces.

---

## Implementation Phases

All phases are done (December 2, 2026). The list is kept as a record of what each phase covered. The estimates were the planning figures: **33 to 47 days (estimate)** after v1.5 (Section B9), superseding 49 to 67.

- **Phase 0 (Owner): done** (November 28 to December 1, 2026). H3 ModelOpt NVFP4 bases, Ref2VA gate pass, run-time LoRA budget. See `phase0/README.md`
- **Phase 1 (done):** Project lock (H3 only) plus `h3_base_variant`, `FamilyAdapter` / `CoreOperation` interface (continuation and consistency first), Celery queues, library
- **Phase 2 (done):** Import Model pipeline (H3 converter, ModelOpt path)
- **Phase 3 (done):** H3 adapter for all five core operations, then Seed Hunter extras
- **Phase 4 (done):** Prompt IDE, LoRA gate, ASR/SAM
- **Phase 5 (done):** NLE seams, Vast.ai, native Redis installer
- **After Phase 5 (done):** RelayVSR X2 upscaler for shots, Stage-2, and timeline export (v1.5 B11); paid-connection banner and Terminate now (B12); first completed live Vast.ai render; Redis 7.4 pin
- **December 2 to 4, 2026 (done):** first clean install with `--env-root` (B7-04); `start.sh` leaves a running copy alone and has `--stop` (B7-05); Admin full access, phase selector and account protection (B13)
- **December 6 to 8, 2026 (done):** v1.6 (FLUX character stills, Characters, face pass, Klein item edits, resolution whitelist, staged memory, Ref2VA block streaming at 1344x768); single-user mode; trailer tools (audio tracks, callouts, script import, local TTS, large-group FL2VA); save and load, asset library, incremental re-render; the HH NaughtyList trailer and its fixes; CI on the self-hosted runner; job progress bars; ComfyUI H3 import; clone-relative folders; model downloads in the installer; LoRA descriptions, ratings, previews, delete and merge

**Incremental delivery:** Each phase ends with a runnable checkpoint. Commit after each work package.

---

## Database Migrations

Use Alembic for all schema changes:

```bash
# Create migration
alembic revision --autogenerate -m "Add workflow_profile and model_registry extensions"

# Apply
alembic upgrade head
```

**Migration rules:**
- Use `op.batch_alter_table()` for SQLite compatibility (v1 uses SQLite in dev, Postgres in prod)
- Provide both `upgrade()` and `downgrade()`
- Test rollback before committing
- Never drop data without a backup path

---

## Testing

Run existing tests to verify you haven't broken v1:

```bash
# Backend tests: run from the repo root (pyproject.toml sets testpaths to backend/tests)
python -m pytest backend/tests -v

# v1 phase verification scripts: they call sys.exit(), so run them with python, not pytest
python tests/test_phase5.py
python tests/test_phase6.py
python tests/test_phase2_compliance.py   # needs the API running at http://localhost:8000

# Frontend: there is no "npm test" script, so the type check and build are the gate
cd frontend
npm run build
```

**Write tests for new features:**
- Unit tests: `backend/tests/unit/` (existing subfolders are `test_services/` and `test_pipelines/`)
- Integration tests: `backend/tests/integration/` (router tests go in `test_routers/`)
- End-to-end: Use existing test patterns (fixtures are in `backend/tests/conftest.py`)

**Acceptance criteria:** Every addendum feature section lists GIVEN/WHEN/THEN criteria. Write tests that verify these.

---

## Common Patterns

### 1. Adding a FastAPI Router

```python
# backend/routers/models.py
from fastapi import APIRouter, Depends
from backend.dependencies import get_current_user, require_admin
from backend.services.registry_service import RegistryService

router = APIRouter(prefix="/api/models", tags=["models"])

@router.get("/")
async def list_models(
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user)
):
    service = RegistryService(db)
    return await service.list_models(user)
```

Mount in `backend/main.py`:
```python
from backend.routers import models
app.include_router(models.router)
```

### 2. Adding a Celery Task

```python
# backend/tasks/generation_tasks.py
from backend.celery_app import celery_app

@celery_app.task(name="generation.render_h3", queue="gpu_h3")
def render_h3_task(job_id: str):
    # Celery tasks are synchronous. Reuse the v1 helpers already in this file:
    # _update_job_status() opens a sync SQLAlchemy Session, and
    # _publish_progress() publishes to the Redis channel job:{job_id}.
    _update_job_status(job_id, "running")
    # ... task logic
    _publish_progress(job_id, progress_pct=50, current_step=11, total_steps=22)
```

### 3. Adding a SQLAlchemy Model

```python
# backend/models/workflow_profile.py
from sqlalchemy import Column, String, Boolean
from sqlalchemy.orm import Mapped, mapped_column
from backend.database import Base
import uuid

class WorkflowProfile(Base):
    __tablename__ = "workflow_profiles"
    
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    key: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # ... more fields
```

### 4. Redis Pub/Sub for WebSocket Progress

```python
# Backend publishes
redis_client.publish(f"job:{job_id}", json.dumps({
    "progress": 75,
    "status": "rendering",
    "message": "Frame 18/22"
}))

# Frontend subscribes (useWebSocket hook already exists in v1)
const { data, isConnected } = useWebSocket(`/api/ws/jobs/${jobId}`);
```

---

## Secret Management

**Admin-managed `.env` (server-side):**
```bash
CIVITAI_API_KEY=sk-...
HF_TOKEN=hf_...
```

**Per-user overrides (optional):**
```python
# backend/services/settings_service.py
def get_civitai_key(user: User) -> str:
    # Check user override first, then admin .env
    return user.civitai_api_key_override or os.getenv("CIVITAI_API_KEY")
```

**Never return secrets in API responses:**
```python
# ❌ BAD
{"civitai_api_key": "sk-abc123"}

# ✅ GOOD
{"civitai_api_key_is_set": true}
```

**Never log secrets:**
```python
# ❌ BAD
logger.info(f"Using API key: {api_key}")

# ✅ GOOD
logger.info("Using configured API key (redacted)")
```

---

## Model Registry Seed

Seed the first-party model pack on startup or migration:

```python
# backend/seed.py
VIDEO_MODELS = [
    # v1.5: H3 only. One generator row per (base variant, partition), plus companions (text encoder, video VAE, audio VAE)
    {"machine_key": "minimax_h3_turbo4_fl2va", "name": "MiniMax H3 4-step turbo (FL2VA)", "type": "video", "hf_repo": "MiniMaxAI/MiniMax-H3", ...},
    {"machine_key": "minimax_h3_turbo4_ref2va", "name": "MiniMax H3 4-step turbo (Ref2VA)", "type": "video", "hf_repo": "MiniMaxAI/MiniMax-H3", ...},
    # ... turbo8 and quality rows; see backend/seed.py
]

IMAGE_MODELS = [
    {"machine_key": "krea_2_turbo", "name": "Krea 2 Turbo", "type": "image", "hf_repo": "krea/Krea-2-Turbo", ...},
    {"machine_key": "z_image_turbo", "name": "Z-Image-Turbo", "type": "image", "hf_repo": "Tongyi-MAI/Z-Image-Turbo", ...},
    {"machine_key": "flux_3_image_klein", "name": "FLUX 3 Image Klein", "type": "image", "hf_repo": "black-forest-labs/flux-3-image-klein", ...},
    {"machine_key": "minimax_h3_image", "name": "MiniMax-H3-Image", "type": "image", "hf_repo": "MiniMaxAI/MiniMax-H3-Image", ...},
]

# Full model links:
# VIDEO MODELS:
# - MiniMax H3: https://huggingface.co/MiniMaxAI/MiniMax-H3 (only video family since v1.5)
# IMAGE MODELS:
# - Krea 2 Turbo: https://huggingface.co/krea/Krea-2-Turbo (gated)
# - Krea 2 Raw: https://huggingface.co/krea/Krea-2-Raw (gated, for LoRA training)
# - Z-Image-Turbo: https://huggingface.co/Tongyi-MAI/Z-Image-Turbo
# - FLUX 3 Image Klein: https://huggingface.co/black-forest-labs/flux-3-image-klein (gated)
# - MiniMax-H3-Image: https://huggingface.co/MiniMaxAI/MiniMax-H3-Image
```

**After Phase 0:** Read `phase0/results/*.json` and update `fits_target_vram` only when `status` is `pass` or `fail_vram`. `gated_no_access` stays pending.

---

## Questions or Blockers?

If you encounter:
- **TBD items** → Stub behind a feature flag and move on
- **Missing Phase 0 results, or `gated_no_access`** → Leave the model pending. Do not record a VRAM failure. Models stay inactive until the owner re-runs.
- **Unclear spec** → Follow the addendum; if truly ambiguous, implement the safest/simplest path
- **v1 conflict** → The addendum wins for changed rows (see Section A2); v1 wins elsewhere

**DO NOT:**
- Invent model capabilities not in the spec
- Skip Redis/Celery/RBAC
- Add ComfyUI runtime
- Fake GPU measurements
- Commit secrets

---

## Success Criteria

✅ You've succeeded when:
1. All addendum acceptance criteria pass
2. Existing v1 tests still pass (no regressions)
3. Phase 0 results (when available) are correctly consumed
4. No secrets in git or logs
5. The app still runs on Ubuntu 22.04+, including WSL 2 on a Windows host, without Docker (except optional Vast.ai burst)
6. The 4 personas and role-gated state machine still work
7. Projects are locked to one core video model at creation

**Definition of Done:** See BUILD_GUIDE.md work package definitions of done for each phase.

---

**Start here:** Read the PRD documents and the v1.5 amendment, review the existing code and its tests, and extend what is there. Good luck! 🎬
