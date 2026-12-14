from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings

from backend.repo_paths import (
    REPO_ROOT,
    DEFAULT_LAYOUT,
    REPO_RELATIVE_PATH_KEYS,
    REPO_RELATIVE_PATH_LIST_KEYS,
    resolve_repo_path,
    resolve_repo_path_list,
)


class Settings(BaseSettings):
    DATABASE_URL: str = "sqlite+aiosqlite:///./data/dev.db"
    REDIS_URL: str = "redis://localhost:6379/0"
    SECRET_KEY: str = ""
    ENVIRONMENT: str = "development"
    LOG_LEVEL: str = "INFO"
    STORAGE_BASE_PATH: str = DEFAULT_LAYOUT["STORAGE_BASE_PATH"]

    # Single-user local mode (owner decision, Dec 7, 2026). True: no login, no password and no bearer token; every
    # API and WebSocket request runs as one built-in local Admin who may take every persona action (Engineer,
    # Creative / keyframe artist, Admin). False restores the multi-user JWT login unchanged.
    MM_SINGLE_USER: bool = True

    # Project bundles (Save As / Export Project and Load / Import Project, December 7, 2026). A bundle is a zip with
    # manifest.json and every asset file. Imports over these limits are refused before anything is written.
    BUNDLE_MAX_BYTES: int = 64 * 1024**3          # zip size and total uncompressed size
    BUNDLE_MAX_ENTRIES: int = 50_000
    BUNDLE_MAX_MANIFEST_BYTES: int = 64 * 1024**2
    BUNDLE_MAX_COMPRESSION_RATIO: int = 200       # per entry, against zip bombs

    # JWT
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    JWT_ALGORITHM: str = "HS256"

    # Email (SMTP) - for advanced notifications
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM_ADDRESS: str = ""
    SMTP_USE_TLS: bool = True

    # Webhook for advanced notifications (outbound)
    WEBHOOK_URL: str = ""

    # Phase 0 results consumed by the router and the registry seed (v1.4 A19.2). Empty = <repo>/phase0/results.
    PHASE0_RESULTS_DIR: str = ""

    # MiniMax H3 artifacts registered by the seed (v1.5 B5). H3_MODEL_DIR is the official MiniMaxAI/MiniMax-H3 repo
    # (VAE, audio VAE); H3_CONVERTED_DIR holds the ModelOpt NVFP4 checkpoints written by phase0/modelopt_convert.py.
    # Prefer the WSL Linux filesystem; paths under /mnt/ work but read slowly (INSTALL-03).
    H3_MODEL_DIR: str = DEFAULT_LAYOUT["H3_MODEL_DIR"]
    H3_CONVERTED_DIR: str = DEFAULT_LAYOUT["H3_CONVERTED_DIR"]

    # MiniMax-H3-Image precision, "bf16" or "nvfp4" (owner, December 14, 2026: as much quality as the RTX 5090 gives,
    # even if slower). bf16 reads the vendor shards (H3-Image transformer_diffusers/, H3 text_encoder/) and streams
    # what does not fit on the card; nvfp4 uses the converted checkpoints in H3_CONVERTED_DIR. The 4-bit transformer
    # gave visibly crunchy texture at 1:1; bf16 matched the vendor's own published render.
    H3_IMAGE_TRANSFORMER_PRECISION: str = "bf16"
    H3_IMAGE_TEXT_ENCODER_PRECISION: str = "bf16"
    # MiniMax-H3-Image-PE prompt expansion (the vendor's local stand-in for its API's Context-IR). H3-Image expects a
    # detailed English description of the whole image; a one-line prompt gives flat, generic stills. The expander runs
    # on SGLang in .venvs/pe as a subprocess of the image worker, before the text encoder, and is stopped before the
    # render. A keyframe can turn it off (params.expand_prompt = false). Empty PE dir: IMAGE_MODEL_ROOT/MiniMax-H3-Image-PE.
    H3_IMAGE_PE_ENABLED: bool = True
    H3_IMAGE_PE_DIR: str = ""
    H3_IMAGE_PE_PYTHON: str = ""     # empty: <repo>/.venvs/pe/bin/python (installer)
    # FlashInfer compiles its kernels on first use and needs a full CUDA toolkit that matches the venv's torch (cu130).
    H3_IMAGE_PE_CUDA_HOME: str = "/usr/local/cuda-13.0"
    H3_IMAGE_PE_PORT: int = 30011
    H3_IMAGE_PE_MEM_FRACTION: float = 0.90
    H3_IMAGE_PE_MIN_FREE_GB: float = 23.2      # measured use 22.7 GB (December 14, 2026) plus a margin
    H3_IMAGE_PE_BUILD_JOBS: int = 0           # FlashInfer first-start compile jobs; 0: one per 8 GB of free RAM
    KEEP_FULL_STILLS: bool = True             # keep a still's full render (e.g. 16 MP) beside its canvas cut
    H3_IMAGE_PE_START_TIMEOUT_S: int = 1800   # the first start compiles kernels (about 18 minutes on the owner's PC)
    H3_IMAGE_PE_REQUEST_TIMEOUT_S: int = 1200

    # Import Model (v1.4 A6.2, INSTALL-07): staging, converted-library storage and the python that runs ModelOpt
    # quantization (the import / GPU venv; the API venv has no torch). Empty dirs default under STORAGE_BASE_PATH.
    IMPORT_STAGING_DIR: str = ""
    LIBRARY_STORAGE_DIR: str = ""
    IMPORT_QUANT_PYTHON: str = ""    # empty: <repo>/.venvs/import/bin/python (installer), then ~/.venvs/aimm-modelopt/bin/python
    # Safety-gate sample render (IMPORT-10): the shortest clip H3 renders (124 frames = 17*7+5, 5 s at 24 fps; the
    # Diffusers pipeline refuses anything outside 124 to 345, measured 2026-12-02).
    IMPORT_GATE_FRAMES: int = 124
    IMPORT_GATE_STEPS: int = 4

    # H3 core operations (Phase 3; v1.4 A9, v1.5 B4/B5). Defaults are starting points for the owner, not measurements.
    # Continuation overlap (CONT-01, v1.5 B4-03): 22, 39 or 56 frames of the source's end, video and audio; default 22.
    # Diffusers Ref2VA reads a reference video at 2 fps in pairs and refuses fewer than 13 frames, so 5 is not legal.
    H3_CONTINUE_OVERLAP_FRAMES: int = 22
    # CONT-03 / v1.5 B5-04 (owner decision 2026-12-02: offer both). Each continuation may choose the quality base
    # (Turbo off, H3_CONTINUE_QUALITY_STEPS); this is the default when it does not choose.
    H3_CONTINUE_QUALITY_BASE: bool = False
    H3_CONTINUE_QUALITY_STEPS: int = 12
    # Reference labels follow the diffusers presentation (<Picture i>, <Video k>, <Audio j>). {prompt} is the shot's.
    H3_PROMPT_CONTINUE: str = "<Video 1> Continue this shot without a cut. {prompt}"
    H3_PROMPT_EDIT: str = "<Video 1> Keep the camera, timing and subjects of this shot and change it: {prompt}"
    # v1.6 C13-01: the three-seed Stage-1 H3 preview is removed. Shots render at the project canvas.
    # CONT-04: continuations allowed before a quality reset or an acknowledgement (workflow convention, not measured).
    H3_DRIFT_LIMIT: int = 3
    # B5-06: keep the loaded partition between shots of the same project and variant.
    H3_WARM_WORKER: bool = True
    # A GPU worker frees its loaded models (warm H3 runtime, H3-Image and other image models) after this many seconds
    # with no job, so an idle app does not keep the card from other programs. 0 keeps them until the app restarts.
    GPU_IDLE_RELEASE_S: int = 300
    # Stage-2 (PREVIEW-05): the H3 3D latent upscaler is not ported (PREVIEW-08, TBD). Stage-2 upscales to this size
    # with RelayVSR when it is installed (v1.5 B11), otherwise with the labeled ffmpeg lanczos fallback.
    # restore_refine uses H3_RESTORE_UPSCALE_FACTOR when no target height is given.
    H3_STAGE2_SIZE: str = "1600x900"
    H3_LATENT_UPSCALER_AVAILABLE: bool = False
    H3_RESTORE_UPSCALE_FACTOR: float = 2.0
    # GEN-H3-06: latent_lock conditions a Ref2VA render on the forced audio as <Audio 1> (December 13, 2026; how
    # closely the picture follows it is not measured yet). False routes latent_lock to the labelled mux fallback.
    H3_FORCE_AUDIO_LATENT_LOCK: bool = True
    # Phase 4 Note N2-02: weighted RefMods need a Diffusers port of the ComfyUI RefMods nodes (v1.4 R6, TBD).
    H3_REFMODS_AVAILABLE: bool = False

    # Phase 4 Note N3: scene-plan expansion through an OpenAI-compatible chat endpoint (a local llama-server works).
    # The optional key is the Admin secret LLM_API_KEY. Empty base URL: the endpoint answers 503 llm_unavailable.
    LLM_BASE_URL: str = ""
    LLM_MODEL: str = ""
    LLM_TIMEOUT_S: float = 120.0

    # Vast.ai VM worker (v1 PRD 6.4 / 9.5; Phase 5). The API key is the Admin secret VASTAI_API_KEY. The SSH key pair
    # is the Admin's own (private key path, with `.pub` beside it); the app never creates keys. The image and onstart
    # script prepare the instance's Python environment. The first completed live run is in v1.5 B12-09.
    VASTAI_SSH_KEY_PATH: str = ""
    # Vast.ai's own base image (2.5 GB, Python 3.11 in /venv/main). Its layers are cached on many hosts, so it starts
    # in a minute or two. The pytorch/pytorch runtime image (about 8 GB) took 20 to 40 minutes or more to pull on
    # three hosts on December 2, 2026 and those attempts never started. The H3 requirements install torch themselves.
    VASTAI_IMAGE: str = "vastai/base-image:cuda-12.9-mini-py311-2026-11-20"
    # onstart installs ffmpeg and rsync, then touches the ready marker the worker waits for. The Python packages
    # are installed over SSH from requirements/h3.txt after the code is pushed, so the versions are the pinned ones.
    # Runs as root when the container starts. The first part repairs the owner and mode of root's SSH key file for the
    # first five minutes: on the sixth and seventh live runs (December 2, 2026) a host that reused its prepared image
    # refused the key with "bad ownership or modes for file /root/.ssh/authorized_keys". Then ffmpeg and rsync.
    VASTAI_ONSTART: str = (
        "(for i in $(seq 1 30); do chown root:root /root/.ssh /root/.ssh/authorized_keys; chmod 700 /root/.ssh; "
        "chmod 600 /root/.ssh/authorized_keys; sleep 10; done) >/dev/null 2>&1 & "
        "apt-get update -qq && apt-get install -y -qq ffmpeg rsync && touch /root/.aimm_ready")
    VASTAI_DISK_GB: int = 120
    # How long to wait for a rented instance to finish pulling the image. Vast.ai does not bill GPU time while an
    # instance is loading, so waiting is cheap; the first live attempt (December 2, 2026) needed more than 15 minutes.
    VASTAI_START_TIMEOUT_S: float = 2400.0
    VASTAI_REMOTE_ROOT: str = "/workspace/aimm"
    VASTAI_REMOTE_PYTHON: str = "/venv/main/bin/python"
    VASTAI_REMOTE_PATH: str = "/venv/main/bin"   # where the Vast base image keeps python, pip and hf
    # Offer search (Phase 5 live prep): H3 with NVFP4 weights is measured only on the RTX 5090, so offers default to
    # that GPU on verified, reliable hosts. Empty VASTAI_GPU_NAMES searches every GPU with enough VRAM (v1 9.5).
    VASTAI_GPU_NAMES: str = "RTX 5090"
    VASTAI_MIN_RELIABILITY: float = 0.98
    VASTAI_VERIFIED_ONLY: bool = True
    VASTAI_MIN_INET_DOWN_MBPS: int = 500   # hosts with a slow or broken network never finish their own setup
    VASTAI_SSH_WAIT_S: int = 300           # how long a running instance may take to open SSH before it is destroyed
    # Hard spend cap per burst job in USD: every remote step stops when hourly rate x elapsed time would pass it,
    # and the instance is destroyed (owner cap of December 2, 2026).
    VASTAI_MAX_USD_PER_JOB: float = 10.0
    # The instance fetches the H3 VAEs, tokenizer and configs from Hugging Face itself (35 files, about 11 GB, by
    # an allow-list) instead of receiving the local 197 GB model folder. The NVFP4 checkpoints exist only locally and are
    # uploaded. "upload" sends the needed parts of H3_MODEL_DIR instead.
    VASTAI_H3_MODEL_SOURCE: str = "hf"
    VASTAI_H3_HF_REPO: str = "MiniMaxAI/MiniMax-H3"

    # RelayVSR X2 upscaler (v1.4 EDIT-05; owner request December 2, 2026). The app downloads and installs nothing:
    # the weights folder (wan_x2.safetensors, flash_x2.safetensors from lightx2v/RelayVSR_X2), a checkout of
    # github.com/ModelTC/LightX2V and a Python environment with it installed must exist. When any is missing, upscales
    # use the labeled ffmpeg lanczos fallback. Block offload trades speed for memory on a busy card.
    UPSCALER_MODEL_DIR: str = DEFAULT_LAYOUT["UPSCALER_MODEL_DIR"]
    LIGHTX2V_DIR: str = ""       # empty: <repo>/.vendor/LightX2V (installer), then ~/src/LightX2V
    UPSCALER_PYTHON: str = ""    # empty: <repo>/.venvs/upscale/bin/python (installer), then ~/.venvs/aimm-upscale
    UPSCALER_BLOCK_OFFLOAD: bool = False

    # Phase 4 audio and mask tools (Note N5 to N7): folder holding whisper-large-v3-turbo, Qwen3-ASR-1.7B,
    # Qwen3-ForcedAligner-0.6B, VoxCPM2, sam3.1. Run in the audio venv (gpu_audio queue).
    AUDIO_MODEL_ROOT: str = DEFAULT_LAYOUT["AUDIO_MODEL_ROOT"]
    # Caption cue shaping (Note N5): a cue closes at sentence end, at this many characters, or this many seconds.
    CAPTION_MAX_CHARS: int = 84
    CAPTION_MAX_S: float = 6.0

    # Keyframe image models (v1.4 A18): folder holding Krea-2-Turbo, Z-Image-Turbo, flux-3-image-klein, ...
    IMAGE_MODEL_ROOT: str = DEFAULT_LAYOUT["IMAGE_MODEL_ROOT"]
    # FLUX.1 Dev (v1.6 C1). Local Diffusers layout (model_index.json, transformer, text encoders, VAE).
    # The owner's copies live on A:\\AIModelsProd (HOT shortcut diffusion_models/HOT/FLUX1D). Set this to
    # that folder. The app does not download the gated black-forest-labs/FLUX.1-dev repo.
    FLUX1_DEV_DIR: str = DEFAULT_LAYOUT["FLUX1_DEV_DIR"]
    # Character LoRAs (v1.6 C2). A FLUX/FRIENDS-style folder. Relative LoRA file names resolve under it.
    FLUX_LORA_ROOT: str = DEFAULT_LAYOUT["FLUX_LORA_ROOT"]
    # v1.6 C7-03 / C13-03: shots that name two or more Characters route to Ref2VA keep_consistent. The owner turned
    # this on December 7, 2026 after the 1344x768 C6-07 measurements. Set false to route them to FL2VA again.
    REF2VA_MULTI_CHARACTER_AVAILABLE: bool = True
    # v1.6 C5-02: Krea 2 identity edit stays off until Diffusers PR #14370 is available and compared.
    FACE_PASS_KREA_AVAILABLE: bool = False
    # v1.6 C8: a foreign GPU process above this many GB fails the job before the mutex is taken.
    GPU_FOREIGN_PROCESS_LIMIT_GB: float = 1.5
    # WSL 2 hides per-process GPU memory. The preflight then estimates other processes from the card total minus
    # this allowance for the Windows desktop (about 5.4 GB on the owner's PC with ComfyUI idle, Dec 6, 2026).
    GPU_HOST_RESERVED_GB: float = 6.0
    # Comma-separated path prefixes treated as slow disks (C8-02). A match warns; it does not fail the job.
    GPU_SLOW_MOUNTS: str = ""

    # v1.4 IMG-GATE-01: true once MiniMax's written authorization for H3 and H3-Image is on file for this deployment.
    # The seed then registers the MiniMax rows as license "recorded"; otherwise "required_missing" (jobs refused 403).
    MINIMAX_AUTHORIZATION_RECORDED: bool = False

    # Library roots that API paths (scan roots, import paths) must sit under (INSTALL-06). Comma separated.
    LIBRARY_ALLOWED_ROOTS: str = ""

    # Shared provider secrets (v1.4 A4.5): Admin-managed env file (mode 0600, on the Linux filesystem under WSL)
    # and the per-user override directory.
    ADMIN_ENV_FILE: str = ".env"
    USER_SECRETS_DIR: str = "~/.config/aimoviemaker/user_secrets"

    # GPU mutex (v1.4 QUEUE-03): lock TTL, heartbeat interval, and how long a task waits to acquire.
    GPU_MUTEX_TTL_S: int = 120
    GPU_MUTEX_HEARTBEAT_S: int = 30
    # A running job whose progress heartbeat is older than this is shown as "may be stalled".
    JOB_PROGRESS_STALE_S: int = 120
    GPU_MUTEX_WAIT_S: int = 3600

    # extra="ignore": the Admin .env also holds provider secrets (CIVITAI_API_KEY, HF_TOKEN, ...) that are read
    # through backend/secrets_store.py, not as Settings fields (v1.4 A4.5).
    # The clone's own .env, whatever the working directory (workers and scripts may start elsewhere).
    model_config = {"env_file": str(REPO_ROOT / ".env"), "env_file_encoding": "utf-8", "extra": "ignore"}

    @model_validator(mode="after")
    def _resolve_repo_relative_paths(self):
        # A relative value resolves against the repo root; an absolute value is kept as written. An explicit empty
        # value (KEY= in .env) stays empty, which keeps its old meaning of "not configured", so an existing install
        # whose .env blanks a key is not moved to the clone's default folder.
        for key in REPO_RELATIVE_PATH_KEYS:
            # STORAGE_BASE_PATH always had a default (./storage), so an empty value falls back to <repo>/storage.
            default = DEFAULT_LAYOUT["STORAGE_BASE_PATH"] if key == "STORAGE_BASE_PATH" else ""
            setattr(self, key, resolve_repo_path(getattr(self, key), default))
        for key in REPO_RELATIVE_PATH_LIST_KEYS:
            setattr(self, key, resolve_repo_path_list(getattr(self, key)))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
