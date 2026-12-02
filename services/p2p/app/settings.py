"""All P2P settings come from environment / .env files (root .env first, then services\\p2p\\.env).
Every threshold is a setting with the default from docs/P2P_DESIGN.md section 14."""
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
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

    # Identity internal API (hierarchy, partners list). The key is the shared INTERNAL_SERVICE_KEY
    # from the root .env (same value Identity checks). Section 3: hierarchy lives only in Identity.
    identity_url: str = "http://127.0.0.1:8001"
    identity_timeout_s: float = 5.0
    internal_service_key: SecretStr

    # CSV import of master data (Data admin pages, section 3)
    csv_max_bytes: int = 1_000_000
    csv_max_rows: int = 5000

    # Mail adapter (section 11): simulator = local inbox for demos; graph = Microsoft Graph (later)
    mail_mode: Literal["simulator", "graph"] = "simulator"

    # P2P worker (section 11): checks due timers every 5 minutes
    p2p_timer_interval_seconds: int = 300
    # 1 = real time; 1440 = one day becomes one minute (demos). Used for every P2P timer (P1.6: approval wait).
    time_scale: float = Field(default=1.0, gt=0)
    # Partner approval wait (sections 4 stage 5, 7, 14): requester updated daily, ticket closes on day 3.
    approval_wait_days: int = Field(default=3, ge=1)
    approval_reminder_every_days: int = Field(default=1, ge=1)
    # Items not in the catalogue (P1.7, owner decisions 25/26 Nov): daily reminder to procurement while no update
    # came; the RT's finance agent is brought in after 3 days without an update; the requester has 3 days to
    # confirm the cost once a vendor is found.
    sourcing_reminder_every_days: int = Field(default=1, ge=1)
    sourcing_agent_after_days: int = Field(default=3, ge=1)
    cost_confirm_wait_days: int = Field(default=3, ge=1)
    # RFQ (sections 4 stage 6, 7, 14; P2.1, owner decision 27 Nov: calendar hours / TIME_SCALE). Quotes are due
    # 24 hours after the RFQ; at 18 hours vendors with no reply get "quote due in 6 hours"; at 24 hours the agent
    # is asked whether to go ahead. Fewer than MIN_QUOTES vendors asked -> the agent is alerted (section 6).
    rfq_quote_hours: int = Field(default=24, ge=1)
    rfq_vendor_reminder_hours: int = Field(default=18, ge=1)
    min_quotes: int = Field(default=3, ge=1)
    # Finalise (stage 7, P2.3, owner decisions 28 Nov): the recommendation goes to the agent 48 hours after the RFQ
    # (calendar hours / TIME_SCALE), or earlier when every asked vendor has answered. A final amount (excl. GST)
    # more than REAPPROVAL_PCT above the approved amount needs the partner again (section 14: 10%).
    rfq_finalise_hours: int = Field(default=48, ge=1)
    reapproval_pct: Decimal = Field(default=Decimal("10"), ge=0)
    # PO delivery date (stage 8, P2.5, owner decision Q2, 28 Nov: calendar hours / TIME_SCALE). No reply 24 hours
    # after the PO -> one reminder to the vendor (agent in CC); 48 hours -> the agent is alerted.
    po_date_reminder_hours: int = Field(default=24, ge=1)
    po_date_agent_hours: int = Field(default=48, ge=1)
    # Delivery and invoice (stage 9, P3.1, owner decisions 28 Nov; P2P days = 1 day / TIME_SCALE). After the first
    # invoice is saved the requester gets a daily customer note for DELIVERY_CONFIRM_WAIT_DAYS days; on the day after
    # the last one (day 4) the assigned agent gets one email. Invoice sums must agree within INVOICE_SUM_TOLERANCE_INR.
    delivery_reminder_every_days: int = Field(default=1, ge=1)
    delivery_confirm_wait_days: int = Field(default=3, ge=1)
    invoice_sum_tolerance_inr: Decimal = Field(default=Decimal("1"), ge=0)
    # Three-way match (stage 10, P3.2, owner decision 28 Nov): quantity, unit price and GST must be exactly the PO's;
    # the invoice's grand total must equal the PO total within MATCH_TOTAL_TOLERANCE_INR rupees (section 14).
    match_total_tolerance_inr: Decimal = Field(default=Decimal("1"), ge=0)
    # The worker's match catch-up handles at most this many tickets per tick (the rest come in the next ticks).
    match_catch_up_batch: int = Field(default=50, ge=1)
    # Payment (stages 11-12, P4.1, owner decisions 29 Nov): the agent gets a reminder PAYMENT_REMINDER_DAYS_BEFORE
    # days before the invoice due date and one overdue alert on the day AFTER the due date (the due date is the last
    # day to pay). P2P days = 1 day / TIME_SCALE. The worker's payment catch-up handles at most
    # PAYMENT_CATCH_UP_BATCH FTs per tick. Vendor rating weights (D2): on time, first match passed, exceptions.
    payment_reminder_days_before: int = Field(default=3, ge=0)
    payment_catch_up_batch: int = Field(default=50, ge=1)
    rating_w_on_time: Decimal = Field(default=Decimal("0.5"), ge=0)
    rating_w_first_pass: Decimal = Field(default=Decimal("0.3"), ge=0)
    rating_w_exceptions: Decimal = Field(default=Decimal("0.2"), ge=0)

    # Vendor quotes (P2.2, owner decisions 27 Nov). The model is called through Chat's POST /internal/llm/json
    # (B1), so there is one provider, one fallback chain and one token log.
    chat_url: str = "http://127.0.0.1:8003"
    chat_timeout_s: float = 100.0          # heavy tier: up to 30 s per model, then the fallback models
    # Uploaded quote PDFs (B2): STORAGE_BACKEND=local -> folder P2P_STORAGE_DIR, s3 -> MinIO / S3. Nothing erased.
    storage_backend: Literal["local", "s3"] = "local"
    p2p_storage_dir: Path = Path("C:/financeflow/p2p_files")
    s3_endpoint_url: str = "http://127.0.0.1:9000"
    s3_bucket: str = "financeflow-p2p"
    s3_access_key: SecretStr = SecretStr("")
    s3_secret_key: SecretStr = SecretStr("")
    s3_region: str = "us-east-1"
    quote_pdf_max_mb: int = Field(default=5, ge=1, le=25)
    quote_pdf_max_pages: int = Field(default=20, ge=1)
    quote_text_max_chars: int = Field(default=20000, ge=1000)     # email + PDF text sent to the model
    # Total check (B4): unit price x quantity x (1 + GST) within 1% or Rs 500, whichever is lower (section 14).
    quote_total_tolerance_pct: Decimal = Field(default=Decimal("1"), ge=0)
    quote_total_tolerance_inr: Decimal = Field(default=Decimal("500"), ge=0)
    gst_allowed_rates: str = "0,5,18,40"   # comma separated; a rate outside the list -> needs review, never rejected
    quote_validity_default_days: int = Field(default=15, ge=1)   # A1: validity not stated -> 15 days (section 14)
    quote_read_max_attempts: int = Field(default=3, ge=1)       # Chat down: retry, then the agent reads it
    quote_read_retry_minutes: int = Field(default=5, ge=1)
    # A5: for these mail domains the full From address must be the vendor's quote email (company domains: the
    # domain is enough). Comma separated.
    public_mail_domains: str = ("gmail.com,googlemail.com,yahoo.com,yahoo.co.in,yahoo.in,outlook.com,outlook.in,"
                                "hotmail.com,live.com,msn.com,rediffmail.com,icloud.com,me.com,aol.com,"
                                "protonmail.com,proton.me,zohomail.com,zohomail.in,gmx.com,mail.com")
    # The worker touches this file every loop; the Docker healthcheck reads its age.
    p2p_heartbeat_file: Path = PROJECT_ROOT / "logs" / "p2p_worker.heartbeat"
    # Grafana (P4.2): the worker serves its own /metrics (its counters and the tick heartbeat) on this address. In
    # Docker the host is 0.0.0.0 (compose environment); the port is never published. 0 = off.
    p2p_worker_metrics_host: str = "127.0.0.1"
    p2p_worker_metrics_port: int = Field(default=9105, ge=0, le=65535)
    # The read-only gauge collector in the P2P API (app/core/collector.py): refresh every N seconds; a due timer
    # older than the grace is "overdue"; at most N projects get their own budget label (the rest: "other").
    p2p_metrics_collector: bool = True
    p2p_metrics_refresh_seconds: int = Field(default=60, ge=5)
    p2p_metrics_overdue_grace_seconds: int = Field(default=600, ge=0)
    p2p_metrics_max_projects: int = Field(default=50, ge=1)

    # P5 pipeline monitor (demo only): context-layer events of "Explain" on Redis pub/sub (Chat streams them).
    # Off by default. Only the API process explains, so the worker never starts the publisher.
    pipeline_view_enabled: bool = False
    redis_url: str = "redis://127.0.0.1:6379/0"

    outbox_purge_days: int = 7

    def gst_rates(self) -> set[Decimal]:
        return {Decimal(p.strip()) for p in self.gst_allowed_rates.split(",") if p.strip()}

    def public_domains(self) -> set[str]:
        return {p.strip().lower() for p in self.public_mail_domains.split(",") if p.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
