from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Absolute paths, so it works no matter which folder you run commands from.
SERVICE_DIR = Path(__file__).resolve().parents[1]   # ...\services\identity
PROJECT_ROOT = SERVICE_DIR.parents[1]               # ...\finance_support


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Later files win: shared root .env first, then Identity's own .env.
        env_file=(PROJECT_ROOT / ".env", SERVICE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",  # the root .env has other services' values; skip them
    )

    service_name: str = "identity"
    log_level: str = "INFO"

    # Database. No default: Identity must not start without it.
    database_url: SecretStr
    db_pool_size: int = 10
    db_max_overflow: int = 5
    db_statement_timeout_ms: int = 5000

    # Passwords and lockout (design: Identity > Rules)
    min_password_length: int = 12
    max_failed_logins: int = 5
    lock_minutes: int = 15

    # Tokens (design: Identity > Settings)
    access_token_minutes: int = 15
    refresh_token_days: int = 7
    jwt_issuer: str = "financeflow-identity"
    jwt_audience: str = "financeflow"
    # No default: Identity must not start without its signing key.
    jwt_private_key_path: Path
    # Rotation ke baad purani PUBLIC keys (PEM files). Abhi khaali.
    jwt_previous_public_key_paths: list[Path] = []

    # Shared key for service-to-service calls (/internal/...). Same value in the root .env
    # as Chat and Human Support use. No default: Identity must not start without it.
    internal_service_key: SecretStr

    # Housekeeping (design: Database maintenance)
    refresh_token_purge_days: int = 7
    outbox_purge_days: int = 7


@lru_cache
def get_settings() -> Settings:
    """Build settings once and reuse them everywhere."""
    return Settings()
