from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_DIR = Path(__file__).resolve().parents[1]   # ...\services\human_support
PROJECT_ROOT = SERVICE_DIR.parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", SERVICE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    service_name: str = "human_support"
    log_level: str = "INFO"

    database_url: SecretStr            # services\human_support\.env -> ff_support_db
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_statement_timeout_ms: int = 5000

    identity_jwks_url: str
    jwt_issuer: str = "financeflow-identity"
    jwt_audience: str = "financeflow"

    # Only the Chat service may create requests (design). Same value in the root .env for both.
    internal_service_key: SecretStr

    claim_lease_minutes: int = 15      # design: CLAIM_LEASE_MINUTES
    outbox_purge_days: int = 7


@lru_cache
def get_settings() -> Settings:
    return Settings()
