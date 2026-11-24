"""All P2P settings come from environment / .env files (root .env first, then services\\p2p\\.env).
Every threshold is a setting with the default from docs/P2P_DESIGN.md section 14."""
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_DIR = Path(__file__).resolve().parents[1]   # ...\services\p2p
PROJECT_ROOT = SERVICE_DIR.parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", SERVICE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    service_name: str = "p2p"
    log_level: str = "INFO"

    database_url: SecretStr            # services\p2p\.env -> ff_p2p_db as user ff_p2p
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_statement_timeout_ms: int = 5000

    identity_jwks_url: str
    jwt_issuer: str = "financeflow-identity"
    jwt_audience: str = "financeflow"

    # Mail adapter (section 11): simulator = local inbox for demos; graph = Microsoft Graph (later)
    mail_mode: Literal["simulator", "graph"] = "simulator"

    # P2P worker (section 11): checks due timers every 5 minutes
    p2p_timer_interval_seconds: int = 300
    # 1 = real time; 1440 = one day becomes one minute (demos). Read now, used by the supervisor later.
    time_scale: float = 1.0
    # The worker touches this file every loop; the Docker healthcheck reads its age.
    p2p_heartbeat_file: Path = PROJECT_ROOT / "logs" / "p2p_worker.heartbeat"

    outbox_purge_days: int = 7


@lru_cache
def get_settings() -> Settings:
    return Settings()
