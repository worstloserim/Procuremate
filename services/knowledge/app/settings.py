from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_DIR = Path(__file__).resolve().parents[1]   # ...\services\knowledge
PROJECT_ROOT = SERVICE_DIR.parents[1]               # ...\finance_support


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", SERVICE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    service_name: str = "knowledge"
    log_level: str = "INFO"

    # Database
    database_url: SecretStr
    db_pool_size: int = 10
    db_max_overflow: int = 5
    db_statement_timeout_ms: int = 5000

    # Token check (ff_auth) - from the root .env
    identity_jwks_url: str
    jwt_issuer: str = "financeflow-identity"
    jwt_audience: str = "financeflow"

    # Files: "local" = folder STORAGE_DIR (default), "s3" = S3-compatible storage such as MinIO
    storage_backend: Literal["local", "s3"] = "local"
    storage_dir: Path
    s3_endpoint_url: str = "http://127.0.0.1:9000"
    s3_bucket: str = "financeflow-documents"
    s3_access_key: SecretStr = SecretStr("")
    s3_secret_key: SecretStr = SecretStr("")
    s3_region: str = "us-east-1"
    max_upload_mb: int = 25
    min_text_chars: int = 200

    # Chunking and embeddings (design: Knowledge > Settings)
    chunk_size_chars: int = 2000
    chunk_overlap_chars: int = 200
    ollama_url: str = "http://127.0.0.1:11434"
    embed_model: str = "nomic-embed-text"
    embed_dim: int = 768
    embed_batch_size: int = 32

    # Token usage (llm_usage). Local Ollama costs 0; prices only for hosted models (INR per 1M tokens).
    llm_prices_inr: dict[str, dict[str, float]] = {}
    llm_usage_retention_months: int = 13

    # Search
    search_candidates_per_leg: int = 30

    # P5 pipeline monitor (demo only): RAG step events on Redis pub/sub (Chat streams them). Off by default.
    pipeline_view_enabled: bool = False
    redis_url: str = "redis://127.0.0.1:6379/0"


@lru_cache
def get_settings() -> Settings:
    return Settings()
