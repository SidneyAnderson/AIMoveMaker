# Movie Maker: agent handoff (December 8, 2026; updated December 11)

This file lets another AI agent or developer pick up testing and development of Movie Maker (repo
[SidneyAnderson/AIMoveMaker](https://github.com/SidneyAnderson/AIMoveMaker)) where the last session stopped.
It was written against `main` at `6e0697c` ([PR #46](https://github.com/SidneyAnderson/AIMoveMaker/pull/46)).
Every path, command and route below was checked against the code at that commit or comes from the
session notes of December 8, 2026. Where something is only known from notes (mainly the MesaAI deployment
state), it says so.

Read first: [`AGENTS.md`](../AGENTS.md) (hard rules and required reading) and the
[`PRD/README.md`](../PRD/README.md) index. The build contract is the PRD addendum v1.4 as amended by v1.5 and v1.6.

---

## 1. Product and hard rules

Movie Maker is a single-user (`MM_SINGLE_USER=true`), local-first AI movie app. It runs in WSL 2 (Ubuntu 22.04) on
Sid's Windows PC **MesaAI** (RTX 5090, 32 GB). No Docker. The backend is FastAPI + async SQLAlchemy + Alembic +
Celery on Redis. The frontend is React 18 + TypeScript + Vite.

Rules that always apply:

- **Runtime: Diffusers or SGLang only. Never add ComfyUI to the app.** ComfyUI-format files are converted to
  Diffusers once at import (`backend/importer/comfy_quant.py`).
- **MiniMax H3 is the only video model family.** The base variants `turbo4`, `turbo8` and `quality` are the same family.
- **FLUX.1 Dev is used only for LoRA character stills** (plus its LoRAs in `FLUX_LORA_ROOT`).
- **HARD RULE (Sid, December 7, 2026): every artifact (stills, edits, clips, audio, music, export) must be produced
  through the app's own features,** so Sid can open it in the app, edit any segment and re-render it. If the app
  lacks a capability, add it to the app first. No out-of-app shortcuts.
- **Push to the repo with every update.** Open a PR and let CI run.
- **Models stay on A: on MesaAI.** The MesaAI `.env` points model and library folders at A:. Do not move them.
- **RAM is capped at 50%.** `MM_SYSTEM_RAM_BUDGET_FRACTION` defaults to 0.5 and is capped at 0.5 unless
  `MM_SYSTEM_RAM_BUDGET_ADMIN_RAISED` is set (`backend/model_manager.py`). The MesaAI start script exports
  `MM_SYSTEM_RAM_BUDGET_FRACTION=0.5`.
- **Secrets:** never commit or print secrets. API keys come only from environment variables / `.env`
  (`CIVITAI_API_KEY`, `HF_TOKEN`, `VASTAI_API_KEY`). No workarounds for gated Hugging Face repos.
- **MesaAI operations:** every command on MesaAI needs Sid's approval card. Do not touch Producer's ComfyUI on
  port 8188. Never modify `D:\AI_Projects\AIMoveMaker` (reading is OK). The API listens on 0.0.0.0:8000 and stays
  reachable over Tailscale in single-user mode (Sid's decision, December 9, 2026); do not bind it to localhost,
  firewall it or turn the login back on to change that.

---

## 2. Repo layout and architecture

| Path | What it is |
|---|---|
| `backend/main.py` | FastAPI app. All API routes are under `/api`. `/api/health` fails while Redis is down. Startup (lifespan) runs the description backfill and the LoRA rating backfill |
| `backend/config.py`, `backend/repo_paths.py` | Settings. `.env` is read from the clone root. Relative paths are resolved against the clone root (`REPO_ROOT`) |
| `backend/routers/` | HTTP routes: `library.py` (prefix `/models`, imports and scans), `lora_registry.py` (`/loras`), `model_registry.py`, `jobs.py`, `video_clips.py`, `keyframes.py`, `trailer.py`, `finishing.py`, ... |
| `backend/services/` | Business logic, e.g. `import_service.py`, `lora_media_service.py` (rating/preview), `lora_cleanup.py` (delete/merge), `registry_service.py`, `job_progress.py` |
| `backend/importer/` | Import Model pipeline: `detect.py`, `convert.py`, `comfy_quant.py` (ComfyUI int8 ConvRot / fp8 -> Diffusers), `pipeline.py` (stages: detect, convert, NVFP4 quantize, GPU safety gate, disposition) |
| `backend/integrations/civitai.py` | Civitai client: URL parsing (civitai.com and civitai.red, `?fileId=`), source domain, preview download |
| `backend/h3_registry.py`, `image_registry.py`, `audio_registry.py` | Shipped model **packs** that `python -m backend.seed` registers from the model folders and `phase0/results` |
| `backend/descriptions.py`, `backend/lora_rating.py`, `backend/lora_previews.py` | Model/LoRA descriptions; LoRA rating rules; preview image storage (`STORAGE_BASE_PATH/lora_previews`) |
| `backend/engines/`, `backend/pipelines/`, `backend/tasks/` | H3 runtime/worker, RelayVSR upscaler, audio; routing/adapters; Celery tasks |
| `backend/migrations/versions/` | Alembic revisions (one linear chain, see below) |
| `backend/tests/` | pytest: `unit/` and `integration/` (router tests) |
| `frontend/src/` | `views/` (Library at `/library`), `components/loras/` (`LoraLibrary`, `LoraTabs`, `LoraPreview`, `LoraRatingChoice`, `LoraCleanup`), `api/`, `stores/` (`nsfwStore.ts`) |
| `scripts/install.sh`, `scripts/download_models.py` | Installer and foundation-model downloader (section 3) |
| `scripts/ci/backend_tests_wsl.sh` | CI backend test runner (copies the checkout to the Linux filesystem, CPU-only venv) |
| `start.sh` | `./start.sh --api` (real use), `--stop`, no flag (dev with Vite on 3000). Redis if needed, Celery workers `main`, `h3` (`gpu_h3`), `audio` (`gpu_audio`), `import` (`import_cpu`), API on port 8000 (`AIMM_PORT`) |
| `setup.sh` | Older v1 setup (app venv only) |
| `requirements/` | `app.txt` (app venv `venv/`), and per-engine venvs: `h3.txt`, `audio.txt`, `import.txt`, `upscale.txt` |
| `phase0/` | Owner-run GPU test kit and results (`phase0/results`), including `modelopt_convert.py` |
| `PRD/` | Specifications, addenda v1.4-v1.6, and `PRD/results/` build logs |

### Running tests

```bash
# Backend (from the repo root; pyproject.toml sets testpaths = backend/tests)
python -m pytest backend/tests -q
# v1 phase verification scripts call sys.exit(): run them with python, not pytest
python tests/test_phase2_compliance.py; python tests/test_phase5.py; python tests/test_phase6.py
# Frontend: the type check and build are the gate (no npm test)
cd frontend && npm ci && npm run build   # "build" = tsc && vite build
```

Verified on the box at `6e0697c`: **357 backend tests passed**; the frontend build passed.

### CI

`.github/workflows/ci.yml` runs on pushes and pull requests to `main`. Two jobs, both on the self-hosted runner:

- **Backend tests (WSL, CPU)**: `wsl -d Ubuntu-22.04 --cd <workspace> -- bash scripts/ci/backend_tests_wsl.sh`
- **Frontend build (Windows Node)**: `npm ci` then `npm run build` in `frontend/`

Both use `runs-on: [self-hosted, mesaai]`. The MesaAI runner is the **AIMoveMaker** runner `mesaai-aimm` under
`C:\Users\sid\action-runner-SidneyAnderson-Repos\AIMoveMaker` (labels `self-hosted`, `windows`, `x64`, `mesaai`,
`gpu`). CI uses CPU-only PyTorch, so it does not compete for the GPU. The repo is public: never use
`pull_request_target`, and fork PRs are skipped.

### Migrations

Alembic head is **`c9e5a2b7d3f1`** (LoRA rating/preview, PR #44). The full chain:

```
3857d22c304f -> 9b0f7d2c4a91 -> c4e1a9b2d7f3 -> d7a3f0c815e2 -> e8b2c6d4f9a1 -> f3a7d1e5b2c9 ->
a4c8e2f6b1d3 -> b7d3f9a2c6e4 -> c9e5a1b7d3f8 -> d2a6c4e8f1b5 -> a16c0d5e8b71 -> b3f1c7e9d215 ->
d7a2e4c9f610 -> e5b9c3d1a7f2 -> f6c2a8d4e1b7 -> a7c3e9d1b4f2 -> b8d4f1a6c2e9 -> c9e5a2b7d3f1
```

The last three: `a7c3e9d1b4f2` (job progress, PR #39) -> `b8d4f1a6c2e9` (descriptions, PR #42) ->
`c9e5a2b7d3f1` (LoRA rating/preview, PR #44). PRs #45 and #46 added no migration. Apply with
`venv/bin/python -m alembic upgrade head`; check with `venv/bin/python -m alembic current`.

---

## 3. Installer

`scripts/install.sh` is the installer for Ubuntu 22.04+ and WSL 2 (no Docker). `setup.sh` is the old v1 setup.
Run it as **`bash scripts/install.sh`**: its executable bit is missing on `main` (section 7c).

It installs/starts native Redis 7.4, ffmpeg and rsync; builds the app venv and `.venvs/{h3,audio,import,upscale}`;
builds the frontend; creates `.env` (mode 0600) from `.env.example`; creates the default folders and prints the
layout table (step 5b); downloads the foundation models (step 5c); runs migrations and the seed.

Model/installer options: `--models all|none|<comma list>`, `--skip-models` (= `--models none`),
`--skip-h3-convert`, `--skip-apt`, `--skip-venvs`, `--skip-upscaler`, `--skip-frontend`, `--env-root DIR`,
`--dry-run`, `--redis-only`.

### Clone-relative defaults (owner decision, December 8, 2026; PR #41)

| Setting | Default (relative to the clone) | Contents |
|---|---|---|
| `H3_MODEL_DIR` | `models/h3` | MiniMaxAI/MiniMax-H3 Diffusers repo |
| `H3_CONVERTED_DIR` | `models/h3-converted` | ModelOpt NVFP4 H3 checkpoints |
| `IMAGE_MODEL_ROOT` | `models/image` | Krea-2-Turbo, Z-Image-Turbo, flux-3-image-klein(-base), Krea-2-Raw, MiniMax-H3-Image |
| `AUDIO_MODEL_ROOT` | `models/audio` | whisper-large-v3-turbo, Qwen3-ASR-1.7B, Qwen3-ForcedAligner-0.6B, VoxCPM2, Kokoro-82M, sam3.1 |
| `UPSCALER_MODEL_DIR` | `models/upscalers/RelayVSR_X2` | RelayVSR X2 weights |
| `FLUX1_DEV_DIR` | `models/flux1-dev` | FLUX.1 Dev (character stills) |
| `FLUX_LORA_ROOT` | `models/loras/flux` | FLUX character LoRAs (user-supplied) |
| `STORAGE_BASE_PATH` | `storage` | Assets, outputs, snapshots, bundles, `lora_previews` |
| `LIBRARY_STORAGE_DIR` | `storage/library` (empty = under storage) | Converted library: `models/<import id>/` and `loras/<import id>/` as siblings |
| `IMPORT_STAGING_DIR` | `storage/import_staging` (empty = under storage) | Import staging |
| `LIBRARY_ALLOWED_ROOTS` | empty: `<clone>/models`, `<clone>/storage` plus configured storage/H3 folders | Roots that scan/import paths must sit under |
| `IMPORT_QUANT_PYTHON` | empty: `<clone>/.venvs/import/bin/python`, then `~/.venvs/aimm-modelopt/bin/python` | Python for ModelOpt NVFP4 quantization |

Rules (`backend/repo_paths.py`): a relative value resolves against the clone root, an absolute value is kept as
written, and an explicit empty model-folder key means "not configured". Point `LIBRARY_STORAGE_DIR` at the library
folder itself, not its `models` subfolder, or imported LoRAs land in `.../models/loras`.

### Foundation model downloads (PR #43)

`scripts/install.sh` calls `scripts/download_models.py`, which can also be run later as
`python3 scripts/download_models.py [--models ...] [--dry-run] [--skip-h3-convert] [--ignore-disk-check]`.
It downloads **15 Hugging Face repos, about 552 GB**:

| Name | Repo | Size | Gated |
|---|---|---|---|
| `h3` | `MiniMaxAI/MiniMax-H3` (Diffusers layout only) | 210.3 GB | no |
| `z-image-turbo` | `Tongyi-MAI/Z-Image-Turbo` | 32.9 GB | no |
| `klein` | `black-forest-labs/flux-3-image-klein` | 20.3 GB | yes (auto) |
| `klein-base` | `black-forest-labs/flux-3-image-klein-base` | 20.3 GB | yes (auto) |
| `krea-2-turbo` | `krea/Krea-2-Turbo` | 35.7 GB | yes (auto) |
| `krea-2-raw` | `krea/Krea-2-Raw` | 35.7 GB | yes (auto) |
| `h3-image` | `MiniMaxAI/MiniMax-H3-Image` | 135.4 GB | no |
| `h3-image-pe` | `MiniMaxAI/MiniMax-H3-Image-PE` (prompt expander) | 17.9 GB | no |
| `flux1-dev` | `black-forest-labs/FLUX.1-dev` | 33.7 GB | yes (auto) |
| `whisper` | `openai/whisper-large-v3-turbo` | 1.6 GB | no |
| `qwen3-asr` | `Qwen/Qwen3-ASR-1.7B` | 4.7 GB | no |
| `forced-aligner` | `Qwen/Qwen3-ForcedAligner-0.6B` | 1.8 GB | no |
| `voxcpm2` | `openbmb/VoxCPM2` | 5.0 GB | no |
| `kokoro` | `hexgrad/Kokoro-82M` | 0.4 GB | no |
| `sam3.1` | `facebook/sam3.1` | 3.5 GB | yes (manual) |
| `relayvsr` | `lightx2v/RelayVSR_X2` | 10.3 GB | no |

- Downloads use `hf download` / `huggingface-cli download` (resume partial files; complete models are skipped by
  sentinel files). A free-disk check runs first. **LoRAs are never downloaded**; users add them after install.
- Gated repos need `HF_TOKEN` (or `HUGGING_FACE_HUB_TOKEN`) in the environment and the license accepted on the
  model page. Without them the model is skipped with a message naming the page, and the install continues.
- After the H3 download, the installer converts the H3 quality base (`transformer`, `transformer_ref`) and the
  text encoder to NVFP4 with `phase0/modelopt_convert.py` in `.venvs/import`, into `H3_CONVERTED_DIR`. Each
  conversion loads about 66 GB of bf16 weights in CPU RAM. Skip with `--skip-h3-convert`. The turbo4/turbo8 bases
  need MiniMax's turbo LoRAs merged (`--merge-lora`), which are not downloaded.

---

## 4. Deployed environment on MesaAI

(Deployment facts are from the December 8 session notes; they were not re-checked from the box for this file.)

- Windows PC **MesaAI** (user `sid`), RTX 5090. WSL distro **Ubuntu-22.04**, user `sid`. The WSL virtual disk is at
  `A:\WSL`. Run commands as `wsl -d Ubuntu-22.04 -u sid -- bash -lc '...'`.
- **Deployed clone:** `/home/sid/aimm-worktrees/nl-trailer`, serving http://localhost:8000. It was deployed at
  `6e0697c` on December 8, 2026 at 14:57 MST.
- **Data and DB:** `/home/sid/aimm-data` (SQLite DB `/home/sid/aimm-data/aimm.db`); DB backups in
  `/home/sid/aimm-data/backups/` (for example `aimm.db.before-card-rating-20261208-145759`).
- **Environments:** the clone's `.venvs` is a symlink to `/home/sid/aimm-env/.venvs`.
- **Start or restart:** `~/nl_start_app.sh` (or `~/nl_start_app.sh --restart`). It runs `./start.sh --stop` when
  restarting, then `./start.sh --api` detached, with `MM_SYSTEM_RAM_BUDGET_FRACTION=0.5 MM_SINGLE_USER=true`, and
  waits for `/api/health`. It lived in `/tmp` until December 11, when a WSL restart wiped it.
- **MesaAI `.env` overrides** (absolute paths, so clone-relative defaults do not apply there):
  - `LIBRARY_STORAGE_DIR=/mnt/a/models/AIMoveMaker/library/models` (moved from D: on December 8)
  - `IMPORT_QUANT_PYTHON=/home/sid/aimm-worktrees/nl-trailer/.venvs/import/bin/python` (moved off D: on December 8)
  - `LIBRARY_ALLOWED_ROOTS=/mnt/a/CodeModels/models,/mnt/a/models/AIMoveMaker/library` (the D: entry was removed
    on December 11)
  - H3 and FLUX.1 Dev weights on the WSL ext4 disk since December 9 (reading them from `/mnt/a` over 9p cost about
    170 s per H3 render; `PRD/results/H3_Render_Time_2026-12-09.md`):
    `H3_MODEL_DIR=/home/sid/aimm-models/MiniMax-H3` (official layout without its unused bf16 text encoder and
    transformer weights), `H3_CONVERTED_DIR=/home/sid/aimm-models/converted/MiniMax-H3`,
    `FLUX1_DEV_DIR=/home/sid/aimm-models/FLUX.1-dev`. The originals stay on `/mnt/a/CodeModels/models`. A new or
    re-converted H3 checkpoint goes to `/home/sid/aimm-models/converted/MiniMax-H3`, then `python -m backend.seed`.
  - Since December 11 the image models, audio tools and upscaler are on ext4 too: `IMAGE_MODEL_ROOT=/home/sid/aimm-models`
    (MiniMax-H3-Image, Krea-2-Turbo, Z-Image-Turbo, flux-3-image-klein), `AUDIO_MODEL_ROOT=/home/sid/aimm-models/audio`,
    `UPSCALER_MODEL_DIR=/home/sid/aimm-models/upscalers/RelayVSR_X2`. Copies of `/mnt/a/CodeModels/models`, checked by
    bytes and file count. LoRAs (`FLUX_LORA_ROOT`, about 90 MB each) and `LIBRARY_STORAGE_DIR` stay on `/mnt/a`: their
    registry rows hold absolute paths and the gain is under a second per load.
  - The H3-Image NVFP4 transformer (PR #54) converts to `/home/sid/aimm-models/converted/MiniMax-H3/image_transformer-modelopt-nvfp4`.
- **After a WSL restart the app does not start by itself.** Redis comes back as a service; the API and workers do
  not. On December 11 the app had been down since the VM restarted on December 10; `~/nl_start_app.sh` brings it
  back.
  - Still on `/mnt/a`: `IMAGE_MODEL_ROOT`, `AUDIO_MODEL_ROOT`, `UPSCALER_MODEL_DIR`,
    `FLUX_LORA_ROOT=/mnt/a/AIModelsProd/loras/FLUX`, and the library. `STORAGE_BASE_PATH=/home/sid/aimm-data/storage`.

### Typical deploy sequence (inside WSL, clone `/home/sid/aimm-worktrees/nl-trailer`)

1. Check jobs: only the 4 stale "running" `video_generation` rows from December 7 should be present (see backlog).
2. Back up the DB to `/home/sid/aimm-data/backups/aimm.db.before-<topic>-<timestamp>` (sqlite backup API is safer
   than `cp` for a live DB).
3. `git fetch origin && git reset --hard origin/main && git log --oneline -1`
4. `venv/bin/python -m alembic upgrade head` and `venv/bin/python -m alembic current` (expect `c9e5a2b7d3f1`).
5. `(cd frontend && npm run build)`
6. `~/nl_start_app.sh --restart`
7. Health: `curl -s http://127.0.0.1:8000/api/health` (expect `"status":"ok"`), and confirm ComfyUI on 8188 is
   still listening (`ss -ltn | grep :8188`) and untouched.

---

## 5. Recently shipped (December 8, 2026)

All squash-merged to `main`; the MesaAI deploy was at `6e0697c` after PR #46.

| PR | Merge | What |
|---|---|---|
| [#40](https://github.com/SidneyAnderson/AIMoveMaker/pull/40) | `56592e5` | Import converts ComfyUI H3 LoRAs and int8 ConvRot checkpoints instead of rejecting them; the Civitai `?fileId=` is honored |
| [#41](https://github.com/SidneyAnderson/AIMoveMaker/pull/41) | `0886e9d` | Clone-relative default model, library and storage paths (`backend/repo_paths.py`); import quant Python prefers `.venvs/import` |
| [#42](https://github.com/SidneyAnderson/AIMoveMaker/pull/42) | `6bdfc5f` | Every model and LoRA has an editable `description`, filled automatically |
| [#43](https://github.com/SidneyAnderson/AIMoveMaker/pull/43) | `c81ee70` | Installer downloads the foundation models into the default folders |
| [#44](https://github.com/SidneyAnderson/AIMoveMaker/pull/44) | `ee2dc8a` | LoRA content ratings (PG..XXX), preview images, SFW/NSFW tabs with counts, client-side blur for NSFW previews with click-to-reveal and a per-browser "Show NSFW previews unblurred" option |
| [#45](https://github.com/SidneyAnderson/AIMoveMaker/pull/45) | `73a2423` | LoRA delete (soft delete, refused with 409 `resource_in_use` while referenced) and merge of duplicate LoRA rows |
| [#46](https://github.com/SidneyAnderson/AIMoveMaker/pull/46) | `6e0697c` | Civitai rating: model card first, then source domain; unrated "Needs rating" when neither decides |

### LoRA rating rule after PR #46 (`backend/lora_rating.py::decide_rating`)

1. The Civitai model card's own NSFW flag (`model.nsfw`) decides when present: `rating_source = civitai_card`.
   Card NSFW -> R or higher; card not NSFW -> PG-13 if the card's `nsfwLevel` has PG-13, else PG.
2. Otherwise the site the LoRA came from decides: `civitai.red` -> R (NSFW), `civitai.com` -> PG (SFW):
   `civitai_domain`.
3. Neither (local file, no recognizable Civitai URL, or the Civitai call failed): unrated,
   `rating_source = unknown`. The card shows a **"Needs rating"** badge with an SFW/NSFW choice; until the user
   chooses it is shown as NSFW (blurred, on the NSFW tab).

Example images are no longer used for the rating. A user's choice sets `rating_source = user` and is sticky: later
Civitai refreshes never change it. An unrated decision never replaces a rating already decided by Civitai or the
user. The startup backfill re-rates imported rows whose source is `default`, `civitai` (legacy) or `unknown`;
`POST /api/loras/{id}/refresh-civitai` and `POST /api/loras/refresh-civitai` re-read Civitai explicitly.

### LoRA API (prefix `/api/loras`)

`GET /` (with `nsfw=true|false` for a tab, returns `sfw_count`/`nsfw_count`), `POST /`, `GET|PATCH|DELETE /{id}`,
`GET /duplicates`, `GET /{id}/references`, `POST /merge` (`keep_id`, `merge_ids`), `GET|PUT|DELETE /{id}/preview`,
`POST /{id}/refresh-civitai`, `POST /refresh-civitai`. Imports: `POST /api/models/imports`
(`source` = `civitai` | `local`, `civitai_url`, `local_path`, ...), `GET /api/models/imports/{id}`,
`POST /api/models/imports/{id}/disposition` (`delete` | `keep_move` | `keep_in_place`).

---

## 6. Current library state (MesaAI, after the December 8 cleanup)

- **17 active LoRAs.** 25 before cleanup; 8 older duplicate FRIENDS character rows were merged into the newer rows
  and soft-deleted through `POST /api/loras/merge` (DEB, KRISTEN, LANCE, NICK, NICK2, SID, SIERRA, TARA). Kept rows:
  DEB `033b61a1`, KRISTEN `8256ca84`, LANCE `edc12a45`, NICK `131de067`, NICK2 `aa4ebbb2`, SID `cb31eb17`,
  SIERRA `d9a3c44b`, TARA `587d0558`. No files on disk were touched.
- **Retro Fantasy** LoRA id `1b599267-49df-4ef1-8135-32ac03f0104e`, trigger word `retr0Fantasy`, Civitai file 3278075.
  After PR #46: **PG-13**, `rating_source = civitai_card`, source URL on civitai.com, preview present. It sits on the
  SFW tab.
- Rating sources across the 17: 1 `civitai_card` (Retro Fantasy), 16 `default` (character LoRAs added directly,
  not imported). **17 SFW / 0 NSFW.**
- A/B test project: `ba59f0ab-4ce4-435d-8af1-f2889446a0d6` "LoRA A/B: Retro Fantasy (Dec 8)" (3 s clips, seed 424242,
  turbo4); the with-LoRA clip is clearly restyled.

---

## 7. Open items waiting on Sid

Updated December 11, 2026.

a. ~~**Three "Synthetic H3 VRAM-test" LoRAs** and the test project "v1.6 GPU test run 2026-12-06"~~ Resolved
   December 8: the project was deleted and the three LoRAs (`c1b22527…`, `ef528a6a…`, `23b9379d…`) soft deleted
   through the app (checked December 11). Their files under `/mnt/a/MovieMakerTests` are test files, not app storage,
   and stay.
b. ~~**Orphan SIERRA2 row `5d2c50b6`**~~ Resolved December 9: unlinked from the library Sierra and soft deleted
   through the app (its file had been renamed to `T-WHITEY.safetensors`, which has its own row `6a7f55ff`). SIERRA
   (`d9a3c44b`, the only Sierra LoRA on A: or E:) is now the library Sierra's keeper, set through the app; it is the
   LoRA the trailer's Sierra used on December 7.
c. ~~`scripts/install.sh` is mode 100644~~ Fixed December 8 (exec bit restored by a git push).
d. ~~**turbo4 at 4 model evaluations**~~ Decided December 13: turbo4 now runs `num_inference_steps=5` (4 model
   evaluations; `H3_VARIANT_DEFAULT_STEPS` in `backend/core_video.py`). In the same-seed A/B of December 11, 3
   evaluations doubled a bottle in FL2VA and let Ref2VA faces drift; 4 stayed clean for about 0.2 GB more peak VRAM
   (24.64 GB FL2VA, 28.09 GB Ref2VA at 1344x768). turbo8 and quality are unchanged.
e. ~~**MiniMax-H3-Image measurement**~~ Done December 11 (PR #54, deployed December 13): Phase 0 pass, 19.84 GB
   at 1344x768, 21.37 GB at 16 MP, 20.77 GB for an edit. It is now the default for stills with no named Character.
   No in-app H3-Image job has run yet.
   December 15: H3-Image runs at bf16 by default (`H3_IMAGE_TRANSFORMER_PRECISION`, `H3_IMAGE_TEXT_ENCODER_PRECISION`).
   Sid judged the NVFP4 stills washed out; the bf16 runtime reproduced the vendor's own reference render. The rest of
   the quality gap was the prompt: H3-Image wants a long description, so text-to-image stills are first expanded by
   MiniMax-H3-Image-PE (SGLang in `.venvs/pe`, `backend/engines/h3_image_pe.py`), and the expansion is saved on the
   keyframe and shown in the storyboard. WSL drops the page cache between runs, so every render starts cold: the
   bf16 shards are now read with eight parallel 64 MB reads (`readahead` for resident layers, `FileStager` for
   streamed ones, in `h3_runtime.py`). One buffered stream ran at 0.93 GB/s, eight at 3.97 GB/s. The expanded
   harbour still at 5472x3072, cold: 1,623 s before, 304 s after, pixel-identical output.
   December 16: the first in-app harbour still with an expanded prompt finished in 529 s. Its VAE decode ran about
   300 s on the CPU: the VAE decodes in 256-pixel tiles (about 460 at 16 MP) and, streamed leaf by leaf with
   `low_cpu_mem_usage=True`, re-pinned and copied its weights for every tile. It now moves onto the card for each
   decode or encode call when there is room (7.3 s for the decode alone, 1.95 GB peak; `phase0/results/precision/
   vae_decode/results.json`) and streams from pinned RAM otherwise (34 s). The H3 video VAE (5.57 GB) uses the
   same placement: a 121-frame FL2VA turbo4 shot at 1344x768 rendered in 198 s instead of 294 s with identical
   frames. It streamed from pinned RAM, since the loaded transformer leaves too little room for the resident VAE
   (12.1 s resident against 40.5 s pinned, decode alone). Both VAEs pin their weights into one buffer registered
   with cudaHostRegister on a background thread (0.6 to 3 s, finished long before the decode), so the load is not
   held up. Larger VAE tiles were tried and rejected: 384 px and up decode 3 to 30 times faster but print a grid
   pattern over the whole picture with both VAEs, so the vendor's 256 px tiles stay (`phase0/h3_vae_tile_bench.py`). The expander's first start compiles FlashInfer's FP4 kernels once per `.venvs/pe`;
   `H3_IMAGE_PE_BUILD_JOBS` caps that build (16 parallel compilers filled 50 GB of RAM and 47 GB of swap).
   December 17: a still rendered above the canvas (H3-Image's 5472x3072 for a 1344x768 project) keeps its full
   render beside the canvas cut as `<name>_full.png` (`KEEP_FULL_STILLS`, default on; about 30 MB each). The cut
   still feeds the keyframe and its shots; the full render opens from the keyframe panel and the asset library
   (`GET /api/projects/{id}/assets/{asset_id}/full`) and is deleted with its still. Stills made before this kept
   only the cut, and a project bundle (Save As) carries only the cut.
   December 17: O_DIRECT for the streamed layers was tried and rejected: on a cold 16 MP still the denoise steps read
   at 11 GB/s buffered against 3.9 GB/s direct (render 163 s against 207 s, identical pixels;
   `phase0/results/precision/stream_direct_ab.json`). Both figures count every streamed layer twice: `_tail_layers`
   lists the tail last-first, so FileStager's read-ahead fetches the layer that has just run, misses, and the layer is
   read again (519.5 GB for 6 steps over a 43.2 GB tail; 54.5 GB for one text-encoder pass over 27.2 GB). The second
   read is a page-cache hit; the distinct data runs at about 5 to 8 GB/s. Listing the layers in running order halved
   the reads with identical pixels but made the still no faster (128 to 144 s against 118 to 140 s), and pinning
   19.2 GB of the tail within the RAM budget saved about 14 s of denoise but added 19 to 48 s of load. Both were
   dropped and the order is kept on purpose (`phase0/results/precision/stream_order_pin_ab.json`; measure before
   changing it). Each still's job saves its stream read rate as `reads` on the `h3_image_text_encode` and
   `h3_image_denoise_decode` rows of `route_trace.stages`; a transformer rate far below 11 GB/s means host memory
   pressure squeezed the page cache, as in the slow December 16 run, which was not reproduced. A GPU worker now
   frees its loaded models (the warm H3 runtime, H3-Image and the other image models) after `GPU_IDLE_RELEASE_S`
   with no job (default 300 s; `backend/gpu_idle.py`); before that the H3-Image model held 24.75 GB until the app
   restarted. Cancel now stops a running job too: the progress reporter reads the job's status at each stage and
   denoise step (at most once a second) and raises `JobCancelled`, a BaseException so the render path's broad
   `except Exception` fallbacks pass it on; the task leaves the row `cancelled`, attaches nothing, does not retry,
   and a shot goes back to its state before the render. `_update_job_status` never overwrites `cancelled`. The
   same still through the app after the deploy took 190 s, then 156 s, from submit to done, and kept its 5472x3072
   full render.
f. **LoRAs come from CivitAI** (Sid, December 11). The Hugging Face import (PR #50) stays, but no live Hugging Face
   LoRA import is planned.

---

## 8. Backlog

- ~~4 stale `video_generation` jobs from December 7~~ Cancelled through the app on December 8. All four belonged to
  the test project in 7a. Project delete now refuses a project with queued or running jobs (409
  `project_has_active_jobs`) and removes its jobs, characters, overlays, mix and prompt history.
- ~~The D: entry in MesaAI's `LIBRARY_ALLOWED_ROOTS`~~ Removed December 11.
- ~~Hugging Face description fetch is not wired~~ Done December 9: imports accept `source` `huggingface`
  (v1.6 Section C18); the model card feeds the description.
- ~~PRD docs: IMPORT-09~~ Amended by v1.6 Section C17-04 (December 8).
- ~~turbo4 renders report 3 steps~~ Correct, not a display bug: `MiniMaxH3Scheduler.set_timesteps(n)` builds `n`
  sigma points including the terminal 0, so a render makes `n - 1` model evaluations. Since December 13 turbo4
  runs 5 (4 evaluations, item 7d); turbo8 runs 7.
- ~~The import safety gate shows no progress~~ Fixed December 8: the gate reports "Safety gate: test load", "test
  render" with the denoise step counter (70 to 95 percent) and "checking the render", with a heartbeat, and the
  Library import list shows the job's progress bar.
- The NSFW blur is client-side only: `GET /api/loras/{id}/preview` always returns the original image. Sid
  confirmed on December 11 that this is fine.
- ~~The `.docx` copies of the v1.5 and v1.6 addenda predate the December 8 text~~ Regenerated December 11 with
  pandoc 3.9 from the `.md` files, using the old `.docx` as the style reference.
- ~~Inline timeline editor~~ Built December 17 (owner request of December 13): drag clips in time and onto another
  track of their kind, trim heads and tails (a head trim moves the in-point, so the picture stays put), split at the
  playhead, volume and fades per clip, track mute and lock, zoom and a preview that plays the cut like the export.
  Edits never overlap clips on one track. `frontend/src/components/timeline/timelineEdit.ts` holds the rules; the
  server checks the same ones (`timeline_service._check_placement`, `split_clip`). The same PR fixed a WebSocket
  reconnect loop in `useWebSocket` that opened sockets until Chrome refused more. The shot panel gained a Sound row
  (H3 native, lay my audio on top, sync the shot to my audio). Syncing (`latent_lock`) was tried on the card on
  December 17 with a Kokoro voice-over and a close-up portrait: the audio drives the mouth (the prompt words and
  the seed change little), with a moderate fit, not dubbing grade. Sid made sync with no words in the prompt the
  baseline for voice-over shots, and after comparing all three bases the same evening made turbo8 the default
  base for new movies and for voice-over shots (v1.6 C17-06): close to the quality look at under half its time.
- December 17: the first quality-base video renders. One came out all black and was saved as done; the next ran at
  330 s per step instead of 39. Cause of the slowdown: under WSL `torch.cuda.mem_get_info` does not see VRAM held
  by Windows programs (JARVIS about 4.3 GB, the desktop compositor about 3.2 GB), so the planner over-committed
  the card and Windows paged it. `model_manager.free_vram_bytes` now also reads NVML. The black render was not
  reproduced: three diagnostic runs of the same shot (new planner, old planner, old planner with pinned streaming)
  were finite at every block of every step and decoded cleanly, bit for bit alike. The render now fails with
  `render_invalid` at the first NaN or inf (transformer prediction per step, VAE decode, audio), naming the stage,
  so a recurrence says where it starts.
- Image edit research (December 11, `PRD/results/Image_Edit_Options_2026-12-11.md`): Ideogram 4.6 dev is not
  adopted; Krea 2 stays the Route A target, still blocked on Diffusers PR #14370; H3-Image is a candidate identity
  route once measured.

---

## 9. How to resume and test

### Suggested next steps

1. Confirm `git log -1` on `main` (it was `6e0697c` when this was written) and that CI is green.
2. Check section 7 for what still waits on Sid (7d and 7e need the GPU).
3. Pick backlog items; do each as a branch + PR, push without `scripts/install.sh`, wait for CI on `mesaai-aimm`,
   squash-merge when green, then deploy on MesaAI with Sid's approval (section 4).
4. Keep notes in a `NOTES.md` in your work folder so an interrupted run can resume.

### Smoke-test checklist (all through the app, per the hard rule)

- [ ] Backend suite: `python -m pytest backend/tests -q` (357 passed at `6e0697c`). Frontend: `cd frontend && npm run build`.
- [ ] App health: `curl -s http://127.0.0.1:8000/api/health`.
- [ ] **Import a Civitai LoRA:** Library (`/library`) -> "Import a model or LoRA" with a Civitai URL
      (`POST /api/models/imports` with `source: "civitai"`). Wait for the safety gate; status becomes
      `awaiting_disposition`, then choose what to do with the original.
- [ ] **Rating / tab / blur:** check the LoRA's rating and `rating_source` in the library (`GET /api/loras/`).
      A civitai.com card with NSFW false -> SFW tab. A card flagged NSFW, or (with no card flag) a civitai.red
      source -> NSFW tab, preview blurred until the eye button is clicked. A local file with no Civitai data ->
      "Needs rating" badge, blurred on the NSFW tab until SFW or NSFW is chosen. Choose one, refresh from Civitai,
      and confirm the user choice stays.
- [ ] **Descriptions:** every model and LoRA row shows an editable description.
- [ ] **Merge / delete:** Library -> "Find duplicate LoRAs" -> merge (`POST /api/loras/merge`); delete a LoRA that
      is referenced and confirm the 409 `resource_in_use` message lists what uses it.
- [ ] **H3 clip through the app:** in a project, add a shot on the timeline (from a keyframe still) and render it,
      or create a video clip and queue `POST /api/jobs/` with `type: "video_generation"`,
      `source_entity_type: "videoclip"`. Watch the progress bar (note the turbo4 `total_steps` = 3 backlog item),
      then open the result in the app.
- [ ] **Installer (fresh clone, optional):** `bash scripts/install.sh --dry-run` and
      `python3 scripts/download_models.py --dry-run` to see the layout table and download plan without changing
      anything.
