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

    # GPU mutex (v1.4 QUEUE-03): lock TTL, heartbeat interval, and how long a task waits to acquire.
    GPU_MUTEX_TTL_S: int = 120
    GPU_MUTEX_HEARTBEAT_S: int = 30
    GPU_MUTEX_WAIT_S: int = 3600

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


@lru_cache
def get_settings() -> Settings:
    return Settings()
