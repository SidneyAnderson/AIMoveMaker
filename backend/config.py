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

    # H3 core operations (Phase 3, v1.5 B4/B5). Defaults are starting points for the owner to tune, not measurements.
    # Continue shot conditions Ref2VA on the last H3_CONTINUE_OVERLAP_FRAMES frames of the source (48 = 2 s).
    H3_CONTINUE_OVERLAP_FRAMES: int = 48
    # Reference labels follow the diffusers presentation (<Picture i>, <Video k>, <Audio j>). {prompt} is the shot's.
    H3_PROMPT_CONTINUE: str = "<Video 1> Continue this shot without a cut. {prompt}"
    H3_PROMPT_EDIT: str = "<Video 1> Keep the camera, timing and subjects of this shot and change it: {prompt}"
    H3_SEED_HUNTER_PREVIEWS: int = 3
    # UI hint only: a continuation chain this long shows a drift indicator (not a measured threshold).
    H3_DRIFT_WARN_AFTER: int = 3
    # B5-06: keep the loaded partition between shots of the same project and variant.
    H3_WARM_WORKER: bool = True
    # restore_refine fallback (v1.5 B4): ffmpeg lanczos upscale factor when no spatial upscaler is registered.
    H3_RESTORE_UPSCALE_FACTOR: float = 2.0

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
