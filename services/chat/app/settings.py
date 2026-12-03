from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_DIR = Path(__file__).resolve().parents[1]   # ...\services\chat
PROJECT_ROOT = SERVICE_DIR.parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", SERVICE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    service_name: str = "chat"
    log_level: str = "INFO"

    database_url: SecretStr
    db_pool_size: int = 10
    db_max_overflow: int = 5
    db_statement_timeout_ms: int = 5000

    # Token check (ff_auth), from the root .env
    identity_jwks_url: str
    jwt_issuer: str = "financeflow-identity"
    jwt_audience: str = "financeflow"

    # Other services
    identity_url: str = "http://127.0.0.1:8001"
    knowledge_url: str = "http://127.0.0.1:8002"
    knowledge_timeout_s: float = 8.0
    support_url: str = "http://127.0.0.1:8004"
    support_timeout_s: float = 5.0
    p2p_url: str = "http://127.0.0.1:8005"   # P2P's own address: /internal is not routed by the gateway
    p2p_timeout_s: float = 5.0
    # Purchase dialog (owner decision 2 Dec): the requester's own earlier draft or stopped request (Chat's
    # messages.p2p_step) can be offered again for this many days after its last step.
    p2p_draft_reuse_days: int = 7
    internal_service_key: SecretStr     # root .env, same value as Human Support: only Chat creates requests
    escalation_offer_hours: int = 24    # design: ESCALATION_OFFER_HOURS
    stream_word_delay_ms: int = 30      # /v1/chat/stream: pause between words of the checked answer

    # Models (design: light for intent, heavy for answers, then local Ollama)
    groq_api_key: SecretStr
    groq_light_model: str = "openai/gpt-oss-20b"
    groq_heavy_model: str = "openai/gpt-oss-120b"
    groq_timeout_s: float = 30.0          # heavy tier (generate)
    groq_light_timeout_s: float = 10.0    # light tier (contextualize, classify, purchase extraction): then fallback
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_chat_model: str = ""  # e.g. llama3.2:3b after `ollama pull`; empty = no local fallback
    # v3 (2 Dec): classify example "same order again" = purchase_request
    # v4 (2 Dec): reply language (classify returns it), finance topics + tie-break, digits and no-totals rules
    # v5 (2 Dec): purchase_request only for goods and repairs; booking rule in the answer prompt
    # v6 (3 Dec): classify: paying for / booking travel, hotel, cab or food for others or personal use is a
    # finance question, never out_of_scope
    prompt_version: str = "answer-v6"
    # Token prices in INR per 1M tokens, per model: {"model": {"input": x, "cached_input": y, "output": z}}.
    # "cached_input" is optional (falls back to "input"). A model without a price gets cost NULL.
    # Local Ollama models always cost 0. Real values go in services\chat\.env (see .env.example).
    llm_prices_inr: dict[str, dict[str, float]] = {}
    llm_usage_retention_months: int = 13  # llm_usage rows are removed after this (retention job)
    # POST /internal/llm/json (Batch P2.2, owner decision B1, 27 Nov): P2P's quote reader calls the provider here,
    # so there is one fallback chain and one token log. Largest request (all message text together).
    llm_json_max_chars: int = 30000
    # C4: the facts block (provider middleware step 2b), JSON characters after masking; only CONTEXT_STEPS send it
    llm_context_max_chars: int = 3000

    # Retrieval
    retrieval_k: int = 6
    min_score: float = 0.60  # top chunk below this = not enough evidence (tune with the eval set)

    # Answer cache (design: per role group, 2000 answers, 7 days unused)
    redis_url: str = "redis://127.0.0.1:6379/0"
    cache_enabled: bool = True
    cache_max_entries_per_scope: int = 2000
    cache_idle_days: int = 7

    # P5 pipeline monitor (demo only): step events on Redis pub/sub and the admin stream. Off by default; the owner
    # sets PIPELINE_VIEW_ENABLED=true in the root .env (Docker: compose passes it to every service).
    pipeline_view_enabled: bool = False
    pipeline_stream_max: int = 5               # open monitor streams per Chat process (more -> 429)
    pipeline_stream_heartbeat_s: float = 15.0

    # Memory (design: summary every 12 messages, memory shared across a user's chats)
    embed_model: str = "nomic-embed-text"
    summary_every_messages: int = 12
    recent_turns: int = 6
    memory_min_similarity: float = 0.60

    # Retention (design: archive after 30 days without activity; 6 months later cold storage)
    archive_after_days: int = 30
    cold_after_days: int = 180
    cold_storage_dir: Path = Path("C:/financeflow/cold")
    outbox_purge_days: int = 7

    guard_rules_path: Path = SERVICE_DIR / "config" / "guard_rules.yaml"


@lru_cache
def get_settings() -> Settings:
    return Settings()
