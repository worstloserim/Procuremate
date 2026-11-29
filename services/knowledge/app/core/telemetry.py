"""Observability extras (design: Observability). One call in main.py: install_telemetry(app).

1. Secret masking: a filter on every log handler. Tokens, API keys, passwords, DB passwords
   and private keys are replaced with *** before a line is written anywhere.
2. Business metrics from log events: the code already logs pipeline_step, llm_call, ingest_finished ...
   A log handler turns those events into Prometheus metrics, so business code needs no metric calls.
3. HTTP metrics per route template (count, status, latency): ff_api_* (ff_http_* belongs to ff_observability).

The same file is in identity, knowledge and chat (app/core/telemetry.py). Later it moves into ff_observability.
"""
import logging
import re
import time

from prometheus_client import REGISTRY, Counter, Histogram


def _metric(cls, name: str, doc: str, labels=(), **kwargs):
    """Create a metric once. If this module is imported again (tests), reuse the registered one
    instead of failing with 'Duplicated timeseries'."""
    existing = REGISTRY._names_to_collectors.get(name)  # prometheus_client has no public lookup
    return existing if existing is not None else cls(name, doc, labels, **kwargs)

# ---------------------------------------------------------------- 1. secret masking
_PATTERNS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----"), "[PRIVATE KEY]"),
    (re.compile(r"eyJ[\w-]{5,}\.eyJ[\w-]{5,}\.[\w-]{10,}"), "[JWT]"),
    (re.compile(r"gsk_[A-Za-z0-9]{16,}"), "gsk_***"),
    (re.compile(r"(?i)(bearer\s+)[\w\-.~+/]+=*"), r"\1***"),
    (re.compile(r"(\w+(?:\+\w+)?://[^:/\s@]+:)([^@/\s]+)(@)"), r"\1***\3"),  # postgresql://user:PASS@host
    (re.compile(r'(?i)("?(?:password|passwd|secret|api[_-]?key|access_token|refresh_token|authorization)"?'
                r'\s*[:=]\s*"?)([^"\s,&}]+)'), r"\1***"),
]
SENSITIVE_FIELDS = {"password", "new_password", "token", "access_token", "refresh_token",
                    "authorization", "api_key", "groq_api_key", "secret", "private_key"}
_STANDARD = set(vars(logging.LogRecord("x", 0, "x", 0, "x", None, None))) | {"message", "asctime"}

SECRETS_MASKED = _metric(Counter, "ff_secrets_masked_total", "Secrets removed from log lines before writing")


def mask(text: str) -> str:
    masked = text
    for pattern, replacement in _PATTERNS:
        masked = pattern.sub(replacement, masked)
    if masked != text:
        SECRETS_MASKED.inc()
    return masked


def _mask_value(value):
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, dict):
        return {k: ("***" if str(k).lower() in SENSITIVE_FIELDS else _mask_value(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_mask_value(v) for v in value)
    return value


class SecretMaskingFilter(logging.Filter):
    """Runs on each handler. Masking an already masked line changes nothing, so twice is safe."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = mask(record.getMessage())
            record.args = None
            for key, value in list(vars(record).items()):
                if key in _STANDARD:
                    continue
                if key.lower() in SENSITIVE_FIELDS:
                    setattr(record, key, "***")
                else:
                    setattr(record, key, _mask_value(value))
            if record.exc_info and not record.exc_text:
                record.exc_text = logging.Formatter().formatException(record.exc_info)
            if record.exc_text:
                record.exc_text = mask(record.exc_text)
        except Exception:  # masking must never stop a log line
            pass
        return True


# ---------------------------------------------------------------- 2. metrics from log events
STEP_SECONDS = _metric(Histogram, "ff_pipeline_step_seconds", "Time of one chat pipeline step", ["step"],
                         buckets=(0.005, 0.02, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30))
STEP_TOTAL = _metric(Counter, "ff_pipeline_step_total", "Chat pipeline steps by result", ["step", "result"])
LLM_CALLS = _metric(Counter, "ff_llm_calls_total", "LLM calls by model and outcome", ["provider", "model", "outcome"])
LLM_TOKENS = _metric(Counter, "ff_llm_tokens_total", "LLM tokens", ["model", "kind"])
LLM_SECONDS = _metric(Histogram, "ff_llm_call_seconds", "LLM call latency", ["model"],
                        buckets=(0.25, 0.5, 1, 2, 3, 5, 8, 13, 20, 30))
CACHE = _metric(Counter, "ff_cache_lookups_total", "Answer cache lookups", ["result"])
ANSWER_REJECTED = _metric(Counter, "ff_answers_rejected_total", "Answers stopped by output validation", ["reason"])
INGEST = _metric(Counter, "ff_ingest_total", "Document versions processed", ["outcome"])
INGEST_CHUNKS = _metric(Counter, "ff_ingest_chunks_total", "Chunks created by ingestion")
JOBS = _metric(Counter, "ff_job_runs_total", "Retention / housekeeping job runs", ["event"])
ESCALATIONS = _metric(Counter, "ff_escalations_total", "Escalation offers, confirmations, delivered replies",
                      ["event", "reason"])
HANDOFF_EVENTS = _metric(Counter, "ff_handoff_events_total", "Support queue events", ["event"])
# Exact token usage (llm_usage rows). ff_llm_tokens_total above stays as it was.
USAGE_TOKENS = _metric(Counter, "ff_llm_usage_tokens_total", "Exact tokens from the provider's usage data",
                       ["service", "step", "model", "type"])
COST_INR = _metric(Counter, "ff_llm_cost_inr_total", "Cost of model calls in INR (from LLM_PRICES_INR)", ["model"])
USAGE_MISSING = _metric(Counter, "ff_llm_usage_missing_total", "Successful calls that returned no usage", ["model"])
TOKENS_SAVED = _metric(Counter, "ff_llm_tokens_saved_total", "Generate tokens saved by answer cache hits", ["role"])
COST_SAVED = _metric(Counter, "ff_llm_cost_saved_inr_total", "Generate cost saved by answer cache hits", ["model"])
# P4.2 (Grafana "LLM tokens and cost"): cost per step, fallbacks, all models failed, guard blocks. The metrics above
# stay as they were.
USAGE_COST = _metric(Counter, "ff_llm_usage_cost_inr_total", "Cost of model calls in INR by service, step and model",
                     ["service", "step", "model"])
FALLBACKS = _metric(Counter, "ff_llm_fallbacks_total", "Answers that came from a model later in the fallback chain",
                    ["tier", "model"])
ALL_FAILED = _metric(Counter, "ff_llm_all_failed_total", "Requests where every model in the chain failed", ["tier"])
GUARD_BLOCKS = _metric(Counter, "ff_llm_guard_blocks_total", "Model requests stopped by the input guard (no model "
                       "was called)", ["step"])
_TIERS = ("light", "heavy")


_ESCALATION_EVENTS = {"escalation_offered": "offered", "escalation_confirmed": "confirmed",
                      "human_reply_delivered": "delivered"}


def _record_metrics(record: logging.LogRecord) -> None:
    event = record.msg if isinstance(record.msg, str) else ""
    get = lambda name, default=None: getattr(record, name, default)  # noqa: E731
    if event == "pipeline_step":
        STEP_SECONDS.labels(get("step", "?")).observe((get("ms") or 0) / 1000)
        STEP_TOTAL.labels(get("step", "?"), str(get("result") or "continue")).inc()
    elif event == "llm_call":
        model = get("model", "?")
        LLM_CALLS.labels(get("provider", "?"), model, "ok").inc()
        LLM_SECONDS.labels(model).observe((get("latency_ms") or 0) / 1000)
        for kind in ("input", "output"):
            if get(f"{kind}_tokens"):
                LLM_TOKENS.labels(model, kind).inc(get(f"{kind}_tokens"))
    elif event in ("llm_call_failed", "llm_empty_answer"):
        LLM_CALLS.labels(get("provider", "?"), get("model", "?"),
                         "error" if event == "llm_call_failed" else "empty").inc()
    elif event == "cache_result":
        CACHE.labels(get("result", "?")).inc()
    elif event == "answer_rejected":
        ANSWER_REJECTED.labels(str(get("reason") or "?")).inc()
    elif event == "ingest_finished":
        INGEST.labels("ready").inc()
        INGEST_CHUNKS.inc(get("chunks") or 0)
    elif event == "ingest_failed":
        INGEST.labels("failed").inc()
    elif event == "ingest_embedding_unavailable":
        INGEST.labels("embedding_unavailable").inc()
    elif event in ("retention_finished", "housekeeping_finished"):
        JOBS.labels(event).inc()
    elif event in _ESCALATION_EVENTS:
        ESCALATIONS.labels(_ESCALATION_EVENTS[event], str(get("reason") or "-")).inc()
    elif event == "handoff_event":
        HANDOFF_EVENTS.labels(get("event", "?")).inc()
    elif event == "llm_usage":
        model = get("model", "?")
        for kind in ("prompt", "completion"):
            if get(f"{kind}_tokens"):
                USAGE_TOKENS.labels(get("service", "?"), get("step", "?"), model, kind).inc(get(f"{kind}_tokens"))
        if get("cost_inr"):
            COST_INR.labels(model).inc(get("cost_inr"))
            USAGE_COST.labels(get("service", "?"), get("step", "?"), model).inc(get("cost_inr"))
        if get("usage_missing"):
            USAGE_MISSING.labels(model).inc()
    elif event == "llm_tokens_saved":
        if get("tokens_saved"):
            TOKENS_SAVED.labels(get("role", "-")).inc(get("tokens_saved"))
        if get("cost_saved_inr"):
            COST_SAVED.labels(get("model", "?")).inc(get("cost_saved_inr"))
    elif event == "llm_fallback_used":
        tier = str(get("tier") or "?")
        FALLBACKS.labels(tier if tier in _TIERS else "other", get("model", "?")).inc()
    elif event == "llm_all_failed":
        tier = str(get("tier") or "?")
        ALL_FAILED.labels(tier if tier in _TIERS else "other").inc()
    elif event == "llm_input_blocked":   # every guard block passes the provider (P2P's llm_json_blocked too)
        GUARD_BLOCKS.labels(str(get("step") or "unknown")).inc()


class LogMetricsHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            _record_metrics(record)
        except Exception:
            pass  # metrics must never break the request


# ---------------------------------------------------------------- 3. HTTP metrics
HTTP_REQUESTS = _metric(Counter, "ff_api_requests_total", "HTTP requests by route template", ["method", "route", "status"])
HTTP_SECONDS = _metric(Histogram, "ff_api_request_seconds", "HTTP request time by route template", ["method", "route"],
                         buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30))
_SKIP = ("/metrics", "/health")


class HttpMetricsMiddleware:
    """Pure ASGI. Uses the route template (/v1/conversations/{conversation_id}), not the raw path."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path", "").startswith(_SKIP):
            await self.app(scope, receive, send)
            return
        status = {"code": 500}

        async def send_and_watch(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        start = time.perf_counter()
        try:
            await self.app(scope, receive, send_and_watch)
        finally:
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            HTTP_REQUESTS.labels(scope["method"], route, str(status["code"])).inc()
            HTTP_SECONDS.labels(scope["method"], route).observe(time.perf_counter() - start)


# ---------------------------------------------------------------- install
_installed = False
_REASONS = ("insufficient_evidence", "validation_failed", "llm_unavailable", "knowledge_unavailable", "user_requested")


def _start_at_zero() -> None:
    """Create the usual label sets at 0. Without this, Prometheus' increase() misses the first event."""
    for status in ("ANSWERED", "NO_EVIDENCE", "BLOCKED_INPUT", "OUT_OF_SCOPE", "GREETING", "NEEDS_HUMAN",
                   "SERVICE_ERROR"):
        STEP_TOTAL.labels("respond", status)
    for result in ("hit", "miss", "off", "invalidated"):
        CACHE.labels(result)
    for outcome in ("ready", "failed", "embedding_unavailable"):
        INGEST.labels(outcome)
    for reason in _REASONS:
        ESCALATIONS.labels("offered", reason)
        ESCALATIONS.labels("confirmed", reason)
    ESCALATIONS.labels("delivered", "-")
    for event in ("created", "claimed", "renewed", "released", "lease_expired", "replied", "cancelled"):
        HANDOFF_EVENTS.labels(event)
    _usage_at_zero()


# Steps that call a model, per service (the token series start at 0 so Grafana sees the first call)
_USAGE_STEPS = {
    "chat": {"chat": ("contextualize", "classify", "generate", "summarize", "purchase", "p2p_quote_read",
                      "p2p_po_date_read", "p2p_invoice_read", "p2p_quote_explain"),
             "embed": ("memory_embed", "summary_embed")},
    "knowledge": {"chat": (), "embed": ("embed_query", "embed_document", "health_check")},
}
_ROLES = ("employee", "finance_support_agent", "finance_admin", "knowledge_admin", "auditor")


def _usage_at_zero() -> None:
    try:
        from app.settings import get_settings
        s = get_settings()
    except Exception:
        return
    steps = _USAGE_STEPS.get(s.service_name)
    if not steps:
        return
    chat_models = [m for m in (getattr(s, "groq_light_model", None), getattr(s, "groq_heavy_model", None),
                               getattr(s, "ollama_chat_model", None)) if m]
    embed_model = getattr(s, "embed_model", None)
    for step in steps["chat"]:
        for model in chat_models:
            for kind in ("prompt", "completion"):
                USAGE_TOKENS.labels(s.service_name, step, model, kind)
            USAGE_COST.labels(s.service_name, step, model)
    if s.service_name == "chat":
        for tier in _TIERS:
            ALL_FAILED.labels(tier)
            for model in chat_models:
                FALLBACKS.labels(tier, model)
        for step in steps["chat"]:
            GUARD_BLOCKS.labels(step)
    for step in steps["embed"]:
        if embed_model:
            USAGE_TOKENS.labels(s.service_name, step, embed_model, "prompt")
    for model in chat_models + ([embed_model] if embed_model else []):
        COST_INR.labels(model)
        USAGE_MISSING.labels(model)
    if s.service_name == "chat":
        for model in chat_models:
            COST_SAVED.labels(model)
        for role in _ROLES:
            TOKENS_SAVED.labels(role)


def install_logging_extras() -> None:
    """Masking on every handler + the metrics handler on root. Safe to call twice."""
    global _installed
    if _installed:
        return
    masking = SecretMaskingFilter()
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            handler.addFilter(masking)
    logging.getLogger().addHandler(LogMetricsHandler())
    _start_at_zero()
    _installed = True


def install_telemetry(app) -> None:
    install_logging_extras()
    app.add_middleware(HttpMetricsMiddleware)
