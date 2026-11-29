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

from prometheus_client import REGISTRY, Counter, Gauge, Histogram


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
# P2P (P2P_DESIGN.md section 11 Monitoring), from the log events of app/tools/ticket.py and app/supervisor
P2P_TICKETS = _metric(Counter, "ff_p2p_tickets_raised_total", "P2P tickets raised", ["type"])
P2P_REFUSED = _metric(Counter, "ff_p2p_requests_refused_total", "P2P purchase requests refused or put on hold",
                      ["reason"])
P2P_UNASSIGNED = _metric(Counter, "ff_p2p_tickets_unassigned_total",
                         "RT tickets raised with no finance agent available")
P2P_APPROVALS = _metric(Counter, "ff_p2p_approval_events_total",
                        "Partner approval events: sent, approved, self_approved, rejected, expired, reminder, exception",
                        ["event"])
P2P_SOURCING = _metric(Counter, "ff_p2p_sourcing_events_total",
                       "Items not in the catalogue: raised, reminder, agent_alerted, wait_set, vendor_found, "
                       "not_available, cancelled, cost_expired", ["event"])
_SOURCING_LOG_EVENTS = {"sourcing_ticket_raised": "raised", "sourcing_reminder_sent": "reminder",
                        "sourcing_agent_alerted": "agent_alerted", "sourcing_wait_set": "wait_set",
                        "sourcing_vendor_found": "vendor_found", "sourcing_not_available": "not_available",
                        "sourcing_cancelled": "cancelled", "sourcing_cost_expired": "cost_expired"}
_APPROVAL_LOG_EVENTS = {"approval_sent": "sent", "approval_reminder_sent": "reminder",
                        "approval_expired": "expired", "approval_exception": "exception"}
P2P_RFQ = _metric(Counter, "ff_p2p_rfq_events_total",
                  "RFQ events: sent, below_minimum, vendor_reminder, agent_check, not_needed (P2.1)", ["event"])
_RFQ_LOG_EVENTS = {"rfq_sent": "sent", "rfq_vendor_reminder_sent": "vendor_reminder",
                   "rfq_agent_check_sent": "agent_check", "rfq_not_needed": "not_needed"}
P2P_QUOTES = _metric(Counter, "ff_p2p_quote_events_total",
                     "Vendor quote events: received, refused, read_<status>, retry, fields_requested, corrected, "
                     "marked_complete (P2.2)", ["event"])
_QUOTE_LOG_EVENTS = {"vendor_reply_received": "received", "vendor_reply_refused": "refused",
                     "quote_read_retry": "retry", "quote_fields_requested": "fields_requested",
                     "quote_field_corrected": "corrected", "quote_marked_complete": "marked_complete"}
_QUOTE_STATUSES = ("complete", "incomplete", "declined", "needs_review")
P2P_FINALISE = _metric(Counter, "ff_p2p_finalise_events_total",
                       "Stage 7 events: recommended, no_usable, finalised, reapproval, ready_for_po, quote_expired, "
                       "all_declined (P2.3)", ["event"])
_FINALISE_LOG_EVENTS = {"quote_recommended": "recommended", "quote_no_usable": "no_usable",
                        "quote_finalised": "finalised", "reapproval_needed": "reapproval",
                        "ready_for_po": "ready_for_po", "quote_validity_expired": "quote_expired",
                        "quote_all_declined": "all_declined"}           # P2.3a: every vendor declined, closed
P2P_PO = _metric(Counter, "ff_p2p_po_events_total",
                 "Purchase order events: raised, on_hold (P2.4); reply, date_confirmed, date_later, date_asked, "
                 "reminder, agent_alert, fresh_rfq, sourcing_back (P2.5)", ["event"])
_PO_LOG_EVENTS = {"po_raised": "raised", "po_on_hold": "on_hold", "po_reply_received": "reply",
                  "po_date_confirmed": "date_confirmed", "po_date_later": "date_later",
                  "po_date_requested": "date_asked", "po_reminder_sent": "reminder", "po_agent_alerted": "agent_alert",
                  "fresh_rfq_started": "fresh_rfq", "sourcing_back_to_procurement": "sourcing_back"}
P2P_INVOICES = _metric(Counter, "ff_p2p_invoice_events_total",
                       "Invoice events: received, unmatched, read_<status>, second_invoice, duplicate, retry, corrected, "
                       "reviewed (P3.1)", ["event"])
_INVOICE_LOG_EVENTS = {"invoice_received": "received", "invoice_unmatched": "unmatched",
                       "invoice_duplicate": "duplicate", "invoice_read_retry": "retry",
                       "invoice_field_corrected": "corrected", "invoice_reviewed": "reviewed"}
_INVOICE_STATUSES = ("complete", "needs_review")
P2P_DELIVERY = _metric(Counter, "ff_p2p_delivery_events_total",
                       "Delivery confirmation events: requested, reminder, agent_alert, <outcome>, recorded_by_agent "
                       "(P3.1)", ["event"])
_DELIVERY_LOG_EVENTS = {"delivery_confirmation_requested": "requested", "delivery_reminder_sent": "reminder",
                        "delivery_agent_alerted": "agent_alert"}
_DELIVERY_OUTCOMES = ("received_ok", "damaged", "wrong_item", "short_quantity")
P2P_MATCH = _metric(Counter, "ff_p2p_match_events_total",
                    "Three-way match events: passed, failed, exception_raised, exception_updated, exception_resolved, "
                    "return_recorded, round_started, invoice_superseded, invoice_reused, invoice_set_aside, "
                    "email_dismissed, vendor_emailed (P3.2)", ["event"])
_MATCH_LOG_EVENTS = {"match_passed": "passed", "match_failed": "failed", "exception_raised": "exception_raised",
                     "exception_updated": "exception_updated", "exception_resolved": "exception_resolved",
                     "return_recorded": "return_recorded", "delivery_round_started": "round_started",
                     "invoice_superseded": "invoice_superseded", "invoice_reused": "invoice_reused",
                     "invoice_set_aside": "invoice_set_aside", "invoice_email_dismissed": "email_dismissed",
                     "exception_vendor_emailed": "vendor_emailed"}
P2P_PAYMENT = _metric(Counter, "ff_p2p_payment_events_total",
                      "Payment and close events: recorded, penalty_calculated, penalty_waived, deduction_added, "
                      "adjustment_withdrawn, reversed, budget_spent, rating_changed, reminder_sent, overdue_sent, "
                      "ft_cancelled (P4.1)", ["event"])
_PAYMENT_LOG_EVENTS = {"payment_recorded": "recorded", "penalty_calculated": "penalty_calculated",
                       "penalty_waived": "penalty_waived", "deduction_added": "deduction_added",
                       "adjustment_withdrawn": "adjustment_withdrawn", "payment_reversed": "reversed",
                       "budget_spent": "budget_spent", "vendor_rating_changed": "rating_changed",
                       "payment_reminder_sent": "reminder_sent", "payment_overdue_sent": "overdue_sent",
                       "ft_cancelled": "ft_cancelled"}


# P4.2: the P2P worker's heartbeat for Grafana (served by the worker's own /metrics, app/worker.py)
WORKER_LAST_TICK = _metric(Gauge, "ff_p2p_worker_last_tick_timestamp_seconds",
                           "Unix time of the P2P worker's last finished tick")
WORKER_TICK_SECONDS = _metric(Histogram, "ff_p2p_worker_tick_seconds", "Time of one P2P worker tick",
                              buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60))
_WORKER_TICK_EVENTS = ("timers_run", "no timers")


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
    elif event == "ticket_raised":
        P2P_TICKETS.labels(str(get("ticket_type") or "?")).inc()
    elif event == "purchase_refused":
        P2P_REFUSED.labels(str(get("reason") or "?")).inc()
    elif event == "ticket_unassigned":
        P2P_UNASSIGNED.inc()
    elif event in _SOURCING_LOG_EVENTS:
        P2P_SOURCING.labels(_SOURCING_LOG_EVENTS[event]).inc()
    elif event in _APPROVAL_LOG_EVENTS:
        P2P_APPROVALS.labels(_APPROVAL_LOG_EVENTS[event]).inc()
    elif event in _RFQ_LOG_EVENTS:
        P2P_RFQ.labels(_RFQ_LOG_EVENTS[event]).inc()
        if event == "rfq_sent" and get("below_minimum"):
            P2P_RFQ.labels("below_minimum").inc()
    elif event in _QUOTE_LOG_EVENTS:
        P2P_QUOTES.labels(_QUOTE_LOG_EVENTS[event]).inc()
    elif event in _FINALISE_LOG_EVENTS:
        P2P_FINALISE.labels(_FINALISE_LOG_EVENTS[event]).inc()
    elif event in _PO_LOG_EVENTS:
        P2P_PO.labels(_PO_LOG_EVENTS[event]).inc()
    elif event == "quote_read":
        status = str(get("status") or "?")
        P2P_QUOTES.labels(f"read_{status}" if status in _QUOTE_STATUSES else "read_other").inc()
    elif event in _INVOICE_LOG_EVENTS:
        P2P_INVOICES.labels(_INVOICE_LOG_EVENTS[event]).inc()
    elif event == "invoice_read":
        status = str(get("status") or "?")
        P2P_INVOICES.labels(f"read_{status}" if status in _INVOICE_STATUSES else "read_other").inc()
        if get("second_invoice"):
            P2P_INVOICES.labels("second_invoice").inc()
    elif event in _DELIVERY_LOG_EVENTS:
        P2P_DELIVERY.labels(_DELIVERY_LOG_EVENTS[event]).inc()
    elif event in _MATCH_LOG_EVENTS:
        P2P_MATCH.labels(_MATCH_LOG_EVENTS[event]).inc()
    elif event in _PAYMENT_LOG_EVENTS:
        P2P_PAYMENT.labels(_PAYMENT_LOG_EVENTS[event]).inc()
    elif event == "delivery_confirmed":
        outcome = str(get("outcome") or "?")
        P2P_DELIVERY.labels(outcome if outcome in _DELIVERY_OUTCOMES else "other").inc()
        if get("by_type") == "agent":
            P2P_DELIVERY.labels("recorded_by_agent").inc()
    elif event in _WORKER_TICK_EVENTS:
        WORKER_LAST_TICK.set(record.created)
        WORKER_TICK_SECONDS.observe((get("ms") or 0) / 1000)
    elif event == "approval_decided":
        decision = str(get("decision") or "?")
        P2P_APPROVALS.labels("self_approved" if decision == "approved" and get("self_approval") else decision).inc()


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
    for ticket_type in ("rt", "procurement", "finance_tracking", "exception"):
        P2P_TICKETS.labels(ticket_type)
    for reason in ("no_reporting_partner", "project_not_found", "project_closed", "project_owner_not_partner",
                   "task_not_found", "task_closed", "budget_short"):
        P2P_REFUSED.labels(reason)
    for event in ("sent", "approved", "self_approved", "rejected", "expired", "reminder", "exception"):
        P2P_APPROVALS.labels(event)
    for event in _SOURCING_LOG_EVENTS.values():
        P2P_SOURCING.labels(event)
    for event in (*_RFQ_LOG_EVENTS.values(), "below_minimum"):
        P2P_RFQ.labels(event)
    for event in (*_QUOTE_LOG_EVENTS.values(), *(f"read_{s}" for s in _QUOTE_STATUSES)):
        P2P_QUOTES.labels(event)
    for event in _FINALISE_LOG_EVENTS.values():
        P2P_FINALISE.labels(event)
    for event in _PO_LOG_EVENTS.values():
        P2P_PO.labels(event)
    for event in (*_INVOICE_LOG_EVENTS.values(), *(f"read_{s}" for s in _INVOICE_STATUSES), "second_invoice"):
        P2P_INVOICES.labels(event)
    for event in (*_DELIVERY_LOG_EVENTS.values(), *_DELIVERY_OUTCOMES, "recorded_by_agent"):
        P2P_DELIVERY.labels(event)
    for event in _MATCH_LOG_EVENTS.values():
        P2P_MATCH.labels(event)
    for event in _PAYMENT_LOG_EVENTS.values():
        P2P_PAYMENT.labels(event)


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
