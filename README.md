# AI Movie Maker

A local-first AI film studio that runs in the browser (single-user by default; a multi-user login is one setting away). Creatives build a storyboard and canvas; Engineers turn it into shots on a multitrack timeline with one video model, MiniMax H3, then finish, upscale, and export. Everything runs on your own GPU, with an optional paid burst to a rented GPU on Vast.ai.

> **For coding agents:** read [`AGENTS.md`](AGENTS.md) first. To pick up current testing and development, read the handoff [`docs/AGENT_HANDOFF.md`](docs/AGENT_HANDOFF.md). The build contract is the PRD addendum v1.4 as amended by v1.5 and v1.6; the index is [`PRD/README.md`](PRD/README.md).

## Status (December 8, 2026)

The v1 application, all Movie Maker phases and the v1.6 amendment are built and merged (pull requests #3 to #47). The first real film, the 70 second HH NaughtyList trailer, was made entirely in the app on December 7, 2026 ([build log](PRD/results/NaughtyList_Trailer_Build_2026-12-07.md)).

| Part | State |
|---|---|
| v1 application (storyboard, canvas, timeline, roles, snapshots, notifications) | Done |
| Phase 0: MiniMax H3 measured on the RTX 5090 (ModelOpt NVFP4 bases, Ref2VA gate, LoRA budget) | Done |
| Phase 1: one video model per project, core-operation routing, engine queues, library, secrets | Done |
| Phase 2: Import Model pipeline (Civitai, Hugging Face or local file, NVFP4 conversion, GPU safety gate) | Done |
| Phase 3: H3 worker for the five operations, Seed Hunter previews, continuation | Done |
| Phase 4: Prompt IDE, LoRA slots, captions, narration, masks | Done |
| Phase 5: seam finishing, timeline render, Vast.ai burst, native installer | Done |
| RelayVSR upscaler (shots, Stage-2, and timeline export) | Done |
| Paid-connection banner and Terminate now | Done |
| Clean install, start script, Admin access (v1.5 B7-04, B7-05, B13) | Done |
| v1.6: FLUX.1 Dev character stills, Characters, face pass, Klein item edits, resolution whitelist, staged memory | Done |
| Ref2VA at 1344x768 on the 5090 (block streaming), Ref2VA default for multi-character shots | Done |
| Single-user local mode (default) | Done |
| Trailer tools: audio tracks, callouts and titles, script import, local TTS, large-group shots | Done |
| Save and load, asset library, incremental re-render | Done |
| Job progress bars with step counter and ETA | Done |
| Import of ComfyUI H3 checkpoints and LoRAs (converted, not rejected) | Done |
| Installer downloads the foundation models; default folders inside the clone | Done |
| LoRA library: descriptions, content ratings, previews, SFW and NSFW tabs, delete and merge | Done |

## What it does

- **One video model per project.** Each project is locked to MiniMax H3 at creation, with a base variant (`turbo4`, `turbo8`, or `quality`). The lock is permanent.
- **Five shot operations**, and only these appear in the UI: Generate shot, Continue shot, Edit shot, Keep consistent, Restore / refine.
- **One render per shot at the project canvas** (1344x768 for 16:9). The three-take Seed Hunter preview was dropped in v1.6; older preview takes can still be promoted.
- **Continuation.** Continue a shot from its last frames (overlap 22, 39, or 56 frames), with a drift limit and a quality reset.
- **Prompt IDE.** A structured H3 prompt with scene-plan expansion through any OpenAI-compatible endpoint.
- **LoRAs.** Up to three user LoRAs per shot, imported through the library with a GPU safety gate.
- **Captions, narration, masks.** Whisper or Qwen3-ASR with forced alignment, VoxCPM2 narration and voice cloning, SAM 3.1 masks.
- **Seam finishing.** Grades and transitions at the joins between shots, then a timeline render.
- **Upscaling with RelayVSR X2.** Per shot (1080p, 1440p, 4K, 8K), as Stage-2, or for the whole timeline at export. Without the weights the app uses a plain resize and labels it as the fallback.
- **Cloud burst on Vast.ai.** Render one shot on a rented GPU. A banner shows every paid connection with its rate and cost so far, and Terminate now destroys it.
- **Keyframe images.** Z-Image-Turbo, Krea 2, FLUX 3 Image Klein, and FLUX.1 Dev for stills of Characters with their own FLUX LoRA, as a separate image layer, each only at its whitelisted sizes. Face detail pass and Klein item edits on a still. MiniMax-H3-Image runs on NVFP4 checkpoints the installer converts and is offered once they exist; its Phase 0 measurement on this runtime is pending.
- **Characters.** A portrait and a keeper LoRA per character. Shots that name two to five characters render on Ref2VA with their portraits; a larger cast uses FL2VA from a group still.
- **Trailer tools.** Voice-over, music and effects tracks with a mix, timed callouts and titles, a script importer, and local text to speech.
- **Save and load.** Projects save as they are edited, export and import as a bundle with their assets, and re-render only what changed.
- **Single-user by default.** No login; you are the local Admin. With `MM_SINGLE_USER=false` the app has four personas (Admin, Creative, Engineer, Viewer) and a role-gated project state machine: `draft`, `creative_active`, `pending_handoff`, `eng_active`, `pending_return`, `completed`.

## Requirements

| Dependency | Version | Notes |
|---|---|---|
| OS | Ubuntu 22.04 or later | On Windows the app runs inside WSL 2 only. No native Windows install, no Docker. |
| GPU | RTX 5090, 32 GB | The card every figure below was measured on. |
| Python | 3.11 | |
| Node.js | 18 or later | Frontend build |
| ffmpeg | 4.0 or later | |
| Redis | 7.4 | Native `redis-server`; the installer pins apt to the 7.4 line. |

## Install

Run everything from the Ubuntu (or WSL 2) shell, never from PowerShell.

```bash
git clone https://github.com/SidneyAnderson/AIMoveMaker.git
cd AIMoveMaker
scripts/install.sh
./start.sh --api
```

Then open http://localhost:8000. If the app is already running, starting it again says so and changes nothing; `./start.sh --stop` stops it. On a Windows drive under WSL the scripts may lose their run permission after a Windows-side git checkout; `bash start.sh --api` always works. `./start.sh --api` is the mode for real use: the API, the Celery workers, and the built frontend, with no auto-reload. Plain `./start.sh` is the development mode: it adds the Vite dev server on port 3000 and restarts the API whenever a file changes.

`scripts/install.sh` installs and starts native Redis, ffmpeg and rsync; creates the app venv (`venv/`, from `requirements/app.txt`, which pins the measured PyTorch build) and the engine venvs (`.venvs/h3`, `.venvs/audio`, `.venvs/import`, `.venvs/upscale`), with the LightX2V and SAM 3 sources at pinned commits in `.vendor/`; builds the frontend; creates `.env` (mode 0600) from `.env.example`; downloads the foundation models into the default folders (see below); runs the migrations; and seeds the first Admin and the model packs.

| Option | Effect |
|---|---|
| `--redis-only` | Install or upgrade Redis and stop there. Nothing else is touched. Needs root. |
| `REDIS_SERIES=7.4` | The Redis release line apt is pinned to (default 7.4). |
| `--env-root DIR` | Keep the Python environments (`venv`, `.venvs`, `.vendor`) in `DIR` and link them into the repo. Use a folder on the Linux filesystem when the repo is on a Windows drive under `/mnt/`. |
| `--skip-apt` | Skip system packages. |
| `--skip-venvs` | Skip every Python environment. |
| `--skip-upscaler` | Skip `.venvs/upscale` and the LightX2V source. |
| `--skip-frontend` | Skip the frontend build. |
| `--dry-run` | Print what would run. |
| `--models all\|none\|<list>` | Which foundation models to download (default `all`). A comma list uses the names in the download table, for example `--models h3,whisper,kokoro`. |
| `--skip-models` | Same as `--models none`: download nothing. |
| `--skip-h3-convert` | Do not convert the H3 quality base and text encoder to NVFP4 after the H3 download. |

`setup.sh` is the older v1 setup script. It creates only the app venv and does not know the engine environments.

### Model weights

`scripts/install.sh` downloads the foundation models into the default folders inside the clone (see Default layout below), or into the folders `.env` points at with absolute paths. To download them again later, run `python3 scripts/download_models.py`. LoRAs are not downloaded: add them after install (Import Model in the app, or the FLUX character LoRA folder).

The downloads use `hf download` from huggingface_hub, which resumes partial files, and a model whose files are already there is skipped. Before fetching anything the installer checks free disk space against the total still to download and prints a size table. Gated repositories (FLUX.1 Dev, FLUX 3 Image Klein, Krea 2, SAM 3.1) need `HF_TOKEN` in the environment and the license accepted on the model page with that account. Without them the model is skipped with a message naming the page, and the install continues. The token is never printed.

| Name (`--models`) | Hugging Face repo | Size | Gated | Target folder (default) |
|---|---|---|---|---|
| `h3` | `MiniMaxAI/MiniMax-H3` | 210.3 GB | no | `models/h3` |
| `z-image-turbo` | `Tongyi-MAI/Z-Image-Turbo` | 32.9 GB | no | `models/image/Z-Image-Turbo` |
| `klein` | `black-forest-labs/flux-3-image-klein` | 20.3 GB | yes (auto) | `models/image/flux-3-image-klein` |
| `klein-base` | `black-forest-labs/flux-3-image-klein-base` | 20.3 GB | yes (auto) | `models/image/flux-3-image-klein-base` |
| `krea-2-turbo` | `krea/Krea-2-Turbo` | 35.7 GB | yes (auto) | `models/image/Krea-2-Turbo` |
| `krea-2-raw` | `krea/Krea-2-Raw` | 35.7 GB | yes (auto) | `models/image/Krea-2-Raw` |
| `h3-image` | `MiniMaxAI/MiniMax-H3-Image` | 135.4 GB | no | `models/image/MiniMax-H3-Image` |
| `flux1-dev` | `black-forest-labs/FLUX.1-dev` | 33.7 GB | yes (auto) | `models/flux1-dev` |
| `whisper` | `openai/whisper-large-v3-turbo` | 1.6 GB | no | `models/audio/whisper-large-v3-turbo` |
| `qwen3-asr` | `Qwen/Qwen3-ASR-1.7B` | 4.7 GB | no | `models/audio/Qwen3-ASR-1.7B` |
| `forced-aligner` | `Qwen/Qwen3-ForcedAligner-0.6B` | 1.8 GB | no | `models/audio/Qwen3-ForcedAligner-0.6B` |
| `voxcpm2` | `openbmb/VoxCPM2` | 5.0 GB | no | `models/audio/VoxCPM2` |
| `kokoro` | `hexgrad/Kokoro-82M` | 0.4 GB | no | `models/audio/Kokoro-82M` |
| `sam3.1` | `facebook/sam3.1` | 3.5 GB | yes (manual) | `models/audio/sam3.1` |
| `relayvsr` | `lightx2v/RelayVSR_X2` | 10.3 GB | no | `models/upscalers/RelayVSR_X2` |

Sizes are the planned downloads on December 8, 2026, leaving out duplicate copies in other formats (for example the native-format `FL2VA/` and `Ref2VA/` folders of MiniMax-H3, 144 GB each). All of them together are about 552 GB.

**H3 NVFP4 checkpoints.** The H3 registry runs the transformers and the text encoder from ModelOpt NVFP4 checkpoints in `H3_CONVERTED_DIR` (`models/h3-converted`). Nothing converts them on first use, so after the H3 download the installer converts the quality base (FL2VA and Ref2VA) and the text encoder with `phase0/modelopt_convert.py` in `.venvs/import`. Each conversion loads about 66 GB of bf16 weights on the CPU, so a machine with less RAM leans on swap. Opt out with `--skip-h3-convert`. The turbo4 (default) and turbo8 bases are the same weights with MiniMax's turbo LoRA merged before quantizing. Those LoRAs are not downloaded, so convert the turbo bases later with `phase0/modelopt_convert.py --merge-lora` once you have them.

### Default layout

A fresh install keeps every model and storage folder inside the clone (owner decision, December 8, 2026). `scripts/install.sh` creates these folders and prints this table at the end. In `.env`, a relative path is resolved against the clone's root folder, not the working directory, so the API, the workers and the seed agree wherever they are started. An absolute path is used as written, so an existing install that points at another disk keeps its paths. A model folder written as empty (`H3_MODEL_DIR=` and the like) stays empty, meaning "not configured", as before; only a key that is absent gets the clone default. An empty `STORAGE_BASE_PATH` falls back to `<clone>/storage`.

| Setting | Default (relative to the clone) | What goes there |
|---|---|---|
| `H3_MODEL_DIR` | `models/h3` | The official MiniMaxAI/MiniMax-H3 Diffusers repo (transformer, VAEs, text encoder) |
| `H3_CONVERTED_DIR` | `models/h3-converted` | The ModelOpt NVFP4 H3 checkpoints made from it |
| `IMAGE_MODEL_ROOT` | `models/image` | Keyframe image models: `Krea-2-Turbo`, `Z-Image-Turbo`, `flux-3-image-klein`, `MiniMax-H3-Image` |
| `AUDIO_MODEL_ROOT` | `models/audio` | `whisper-large-v3-turbo`, `Qwen3-ASR-1.7B`, `Qwen3-ForcedAligner-0.6B`, `VoxCPM2`, `Kokoro-82M`, `sam3.1` |
| `UPSCALER_MODEL_DIR` | `models/upscalers/RelayVSR_X2` | `wan_x2.safetensors` and `flash_x2.safetensors` from `lightx2v/RelayVSR_X2` |
| `FLUX1_DEV_DIR` | `models/flux1-dev` | The FLUX.1 Dev Diffusers folder, used for character stills with a FLUX LoRA |
| `FLUX_LORA_ROOT` | `models/loras/flux` | FLUX character LoRAs (a `FLUX/FRIENDS`-style folder) |
| `STORAGE_BASE_PATH` | `storage` | Assets, outputs, snapshots, bundles |
| `LIBRARY_STORAGE_DIR` | `storage/library` (empty: under `STORAGE_BASE_PATH`) | The converted library. Imported models go to `storage/library/models/<import id>/` and imported LoRAs to `storage/library/loras/<import id>/`, two sibling folders |
| `IMPORT_STAGING_DIR` | `storage/import_staging` (empty: under `STORAGE_BASE_PATH`) | Staging folder used during an import |
| `LIBRARY_ALLOWED_ROOTS` | empty: `models` and `storage` in the clone, plus the configured storage and H3 folders | Roots that scan and import paths must sit under |

Point `LIBRARY_STORAGE_DIR` at the library folder itself (for example `storage/library`), not at its `models` subfolder; otherwise imported LoRAs land in `.../models/loras`, nested inside `models`.

The import Python environment that runs ModelOpt quantization (`IMPORT_QUANT_PYTHON`) defaults to the installer's `.venvs/import/bin/python` in the clone, then `~/.venvs/aimm-modelopt/bin/python`.

A model with no measured Phase 0 result, or whose folder is missing, stays inactive in the registry.

## First run

| Service | URL |
|---|---|
| Application | http://localhost:8000 |
| API docs (Swagger) | http://localhost:8000/docs |
| Vite dev server | http://localhost:3000 |

**Single-user local mode is the default** (`MM_SINGLE_USER=true`, owner decision December 7, 2026). There is no login screen and no password: every request runs as one built-in local user (`local@moviemaker.local`, Admin), who can do everything the Creative (keyframe artist), Engineer and Admin personas can. Set `MM_SINGLE_USER=false` to bring back the multi-user login; the seed then creates one Admin account, `admin@localhost`, with the password `admin`, which **must be changed at first login**. The multi-user auth code is unchanged and still tested.

Typical flow:

1. Create a project. Pick the H3 base variant.
2. Storyboard: add characters and keyframes, pick each keyframe's characters, and press Generate Still (or Generate All). A character with a keeper FLUX LoRA renders on FLUX.1 Dev with that LoRA; a keyframe without one uses the plain text-to-image default (MiniMax-H3-Image, then Z-Image Turbo).
3. Timeline: press Add Shot, pick the keyframe (its still is the first frame and its characters carry over), and Render the shot. A shot with two or more characters renders with Ref2VA keep-consistent; set the shot's multi-character route to FL2VA to render from the still only.
4. Continue, edit, or keep shots consistent. Add captions, narration, and seam grades.
5. Upscale shots, or choose the upscaler at export.
6. Pick the export size and press Render.

## Measured on the RTX 5090

Single runs on the owner's card, not benchmarks. The full tables are in the v1.5 amendment.

| Work | Result |
|---|---|
| Generate one 124-frame 1024x576 shot | peak about 24.7 GB |
| Continue shot | peak 26.4 GB |
| Keep consistent | peak 27.8 GB |
| Edit a 2 second span | peak 28.7 GB |
| Stage-2 to 1600x900 with RelayVSR | 64 s |
| Upscale one shot to 4K | 141 s, about 26 GB |
| Upscale one shot to 8K (third pass in 9 tiles) | about 15 min, about 19 GB per tile |
| Export a 10 second timeline at 4K with RelayVSR | 213 s |
| One shot on a rented RTX 5090 (Vast.ai) | 58 min, $0.67; about 43 min of that is uploading 40 GB |

H3 renders 124 to 345 frames (5 to 15 seconds at 24 fps). The 4K upscale pass needs about 26 GB, so other GPU use on the machine has to stay under about 6 GB while it runs.

## Paid cloud connections (Vast.ai)

Vast.ai bills GPU time while an instance runs, and storage for as long as the instance exists, even when stopped. Only destroying an instance ends its charges. So:

- Every instance the app creates is destroyed when its job ends, however it ends, and the account is then checked to confirm it is gone.
- A banner on every screen shows each paid connection with its hourly rate, minutes, and estimated cost so far, with a **Terminate now** button.
- Each job has a spend cap (`VASTAI_MAX_USD_PER_JOB`, default 10).
- At startup the app destroys any instance it created that no running job owns.

The API key is the Admin secret `VASTAI_API_KEY`. The SSH key pair is your own; point `VASTAI_SSH_KEY_PATH` at the private key.

## Architecture

- **Backend:** FastAPI with async SQLAlchemy 2.0 and Alembic. SQLite in development, PostgreSQL in production.
- **Queues:** Celery 5 on Redis. The v1 priority queues (`high`, `medium`, `default`, `low`) plus three engine queues: `gpu_h3`, `gpu_audio`, `import_cpu`. A Redis GPU mutex lets one job use the card at a time.
- **Runtime:** Diffusers ModularPipeline with ModelOpt NVFP4 checkpoints for H3. The RelayVSR upscaler runs through LightX2V's own PyTorch runner as a subprocess. No ComfyUI.
- **Realtime:** Redis pub/sub to WebSockets for job progress.
- **Frontend:** React 18, TypeScript, Vite 5, Tailwind, Zustand, TanStack Query.
- **Auth:** JWT access and refresh tokens, optional OAuth. Secrets live in `.env` (mode 0600) and are never returned by the API or written to logs.

## Project structure

```
AIMoveMaker/
  backend/
    main.py, config.py, celery_app.py, seed.py
    models/, schemas/, routers/, services/
    engines/          # H3 worker and runtime, media helpers, audio tools, RelayVSR, tiling
    pipelines/        # core-operation routing and adapters; v1 image and interpolation pipelines
    tasks/            # Celery tasks: h3, audio, import, finishing, vastai
    integrations/     # Civitai, Hugging Face and Vast.ai clients
    migrations/       # Alembic
    tests/            # pytest (unit and integration)
  frontend/src/       # views, components (timeline, prompt, canvas, settings), api, stores
  requirements/       # app.txt (app venv), base.txt, and one file per engine venv: h3, audio, import, upscale
  scripts/            # install.sh, set_secret.sh
  phase0/             # owner-run GPU test kit and its results
  PRD/                # specifications (start at PRD/README.md)
  tests/              # v1 phase verification scripts
  AGENTS.md, setup.sh, start.sh, .env.example
```

## Configuration

Every setting is described in [`.env.example`](.env.example). The ones a new install must set:

| Variable | Default | Description |
|---|---|---|
| `MM_SINGLE_USER` | `true` | Single-user local mode: no login, every request runs as the built-in local Admin. `false` restores the multi-user login |
| `SECRET_KEY` | none | JWT signing secret (multi-user mode) |
| `DATABASE_URL` | `sqlite+aiosqlite:///./data/dev.db` | Database |
| `REDIS_URL` | `redis://localhost:6379/0` | Celery broker and pub/sub |
| `STORAGE_BASE_PATH` | `./storage` | Project files, renders, exports |
| Model folders | none | See the table under Model weights |

On WSL, keep storage and model folders on the Linux filesystem when you can: reads from a Windows drive through `/mnt/` are slow for multi-gigabyte weights.

## Testing

```bash
# Backend suite, from the repo root
python -m pytest backend/tests -v

# v1 phase verification scripts: they call sys.exit(), so run them with python, not pytest
python tests/test_phase5.py
python tests/test_phase6.py

# Frontend: the type check and build are the gate
cd frontend && npm run build
```

CI runs the backend tests and the frontend build on every pull request (`.github/workflows/ci.yml`, self-hosted runner). Latest full run (December 8, 2026): 361 backend tests passed (1 skipped), both v1 scripts exit 0, and the frontend build passes.

## Scripts

| Script | Description |
|---|---|
| `scripts/install.sh` | Installer for Ubuntu and WSL 2 (see Install) |
| `scripts/set_secret.sh` | Store an Admin secret in `.env` without it appearing on screen or in shell history |
| `start.sh --api` | Real use: Redis if needed, the Celery workers, and the API serving the built frontend on port 8000 |
| `start.sh --stop` | Stop a running copy of the app (API and workers), wherever it was started from |
| `start.sh` | Development: the same plus the Vite dev server and API auto-reload |
| `setup.sh` | Older v1 setup (app venv only) |

## Documentation

| Document | Use |
|---|---|
| [`PRD/README.md`](PRD/README.md) | Index of every specification and how they relate |
| [`PRD/addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.4.md`](PRD/addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.4.md) | The build contract |
| [`PRD/addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.5.md`](PRD/addendum/AIMoveMaker_PRD_Addendum_MovieMaker_v1.5.md) | Amendment: H3 only, measured results, the upscaler (B11), paid cloud connections (B12) |
| [`PRD/addendum/AIMoveMaker_PRD_Phase4_Note_v1.0.md`](PRD/addendum/AIMoveMaker_PRD_Phase4_Note_v1.0.md) | Prompt IDE, LoRA slots, captions, narration, masks |
| [`PRD/UI_UX_SPEC.md`](PRD/UI_UX_SPEC.md) | Screens and controls |
| [`phase0/README.md`](phase0/README.md) | The GPU test kit and its results |
| [`docs/AGENT_HANDOFF.md`](docs/AGENT_HANDOFF.md) | Agent handoff (December 8, 2026): rules, layout, installer, MesaAI deployment, recent PRs, library state, open items, backlog, smoke tests |

## License

Proprietary. All rights reserved.
