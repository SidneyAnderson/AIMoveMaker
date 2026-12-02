from pydantic_settings import BaseSettings
from functools import lru_cache


class Settings(BaseSettings):
    DATABASE_URL: str = "sqlite+aiosqlite:///./data/dev.db"
    REDIS_URL: str = "redis://localhost:6379/0"
    SECRET_KEY: str = ""
    ENVIRONMENT: str = "development"
    LOG_LEVEL: str = "INFO"
    STORAGE_BASE_PATH: str = "./storage"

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
    H3_MODEL_DIR: str = ""
    H3_CONVERTED_DIR: str = ""

    # Import Model (v1.4 A6.2, INSTALL-07): staging, converted-library storage and the python that runs ModelOpt
    # quantization (the import / GPU venv; the API venv has no torch). Empty dirs default under STORAGE_BASE_PATH.
    IMPORT_STAGING_DIR: str = ""
    LIBRARY_STORAGE_DIR: str = ""
    IMPORT_QUANT_PYTHON: str = "~/.venvs/aimm-modelopt/bin/python"
    # Safety-gate sample render (IMPORT-10): the shortest clip H3 renders (124 frames = 17*7+5, 5 s at 24 fps; the
    # Diffusers pipeline refuses anything outside 124 to 345, measured 2026-12-02).
    IMPORT_GATE_FRAMES: int = 124
    IMPORT_GATE_STEPS: int = 4

    # H3 core operations (Phase 3; v1.4 A9, v1.5 B4/B5). Defaults are starting points for the owner, not measurements.
    # Continuation overlap (CONT-01, v1.5 B4-03): 22, 39 or 56 frames of the source's end, video and audio; default 22.
    # Diffusers Ref2VA reads a reference video at 2 fps in pairs and refuses fewer than 13 frames, so 5 is not legal.
    H3_CONTINUE_OVERLAP_FRAMES: int = 22
    # CONT-03 / v1.5 B5-04 (owner decision pending): true runs continuation on the `quality` base with
    # H3_CONTINUE_QUALITY_STEPS (Turbo off); false keeps the project's base variant (preflight warns).
    H3_CONTINUE_QUALITY_BASE: bool = False
    H3_CONTINUE_QUALITY_STEPS: int = 12
    # Reference labels follow the diffusers presentation (<Picture i>, <Video k>, <Audio j>). {prompt} is the shot's.
    H3_PROMPT_CONTINUE: str = "<Video 1> Continue this shot without a cut. {prompt}"
    H3_PROMPT_EDIT: str = "<Video 1> Keep the camera, timing and subjects of this shot and change it: {prompt}"
    # Stage-1 previews (PREVIEW-01): three seeds a, a+1000, a+2000 at 0.2 to 0.4 MP (H3 needs multiples of 32).
    H3_PREVIEW_SIZE: str = "768x448"
    # CONT-04: continuations allowed before a quality reset or an acknowledgement (workflow convention, not measured).
    H3_DRIFT_LIMIT: int = 3
    # B5-06: keep the loaded partition between shots of the same project and variant.
    H3_WARM_WORKER: bool = True
    # Stage-2 (PREVIEW-05): the H3 3D latent upscaler is not ported (PREVIEW-08, TBD). The labeled spatial fallback
    # scales to this size with ffmpeg lanczos. restore_refine uses H3_RESTORE_UPSCALE_FACTOR.
    H3_STAGE2_SIZE: str = "1600x900"
    H3_LATENT_UPSCALER_AVAILABLE: bool = False
    H3_RESTORE_UPSCALE_FACTOR: float = 2.0
    # GEN-H3-06: locking forced audio into the H3 latent is TBD; mux_only is the labeled fallback.
    H3_FORCE_AUDIO_LATENT_LOCK: bool = False
    # Phase 4 Note N2-02: weighted RefMods need a Diffusers port of the ComfyUI RefMods nodes (v1.4 R6, TBD).
    H3_REFMODS_AVAILABLE: bool = False

    # Phase 4 Note N3: scene-plan expansion through an OpenAI-compatible chat endpoint (a local llama-server works).
    # The optional key is the Admin secret LLM_API_KEY. Empty base URL: the endpoint answers 503 llm_unavailable.
    LLM_BASE_URL: str = ""
    LLM_MODEL: str = ""
    LLM_TIMEOUT_S: float = 120.0

    # Vast.ai VM worker (v1 PRD 6.4 / 9.5; Phase 5). The API key is the Admin secret VASTAI_API_KEY. The SSH key pair
    # is the Admin's own (private key path, with `.pub` beside it); the app never creates keys. The image and onstart
    # script prepare the instance's Python environment (owner review: no image is measured yet).
    VASTAI_SSH_KEY_PATH: str = ""
    VASTAI_IMAGE: str = "pytorch/pytorch:2.11.0-cuda12.8-cudnn9-runtime"
    # onstart prepares the instance, then touches the ready marker the worker waits for before transferring.
    VASTAI_ONSTART: str = (
        "apt-get update -qq && apt-get install -y -qq ffmpeg rsync && "
        "pip install -q 'diffusers>=0.43' transformers accelerate nvidia-modelopt sqlalchemy pydantic-settings "
        "loguru fastapi httpx av pillow numpy celery redis && touch /root/.aimm_ready")
    VASTAI_DISK_GB: int = 120
    VASTAI_START_TIMEOUT_S: float = 900.0
    VASTAI_REMOTE_ROOT: str = "/workspace/aimm"
    VASTAI_REMOTE_PYTHON: str = "python3"

    # Phase 4 audio and mask tools (Note N5 to N7): folder holding whisper-large-v3-turbo, Qwen3-ASR-1.7B,
    # Qwen3-ForcedAligner-0.6B, VoxCPM2, sam3.1. Run in the audio venv (gpu_audio queue).
    AUDIO_MODEL_ROOT: str = ""
    # Caption cue shaping (Note N5): a cue closes at sentence end, at this many characters, or this many seconds.
    CAPTION_MAX_CHARS: int = 84
    CAPTION_MAX_S: float = 6.0

    # Keyframe image models (v1.4 A18): folder holding Krea-2-Turbo, Z-Image-Turbo, flux-3-image-klein, ...
    IMAGE_MODEL_ROOT: str = ""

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
    GPU_MUTEX_WAIT_S: int = 3600

    # extra="ignore": the Admin .env also holds provider secrets (CIVITAI_API_KEY, HF_TOKEN, ...) that are read
    # through backend/secrets_store.py, not as Settings fields (v1.4 A4.5).
    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
