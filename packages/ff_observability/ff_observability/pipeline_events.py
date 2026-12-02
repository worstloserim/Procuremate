"""Pipeline monitor events (P5, demo only; DESIGN.md section 11 "Pipeline monitor").

Every step of the chat graph, the RAG search and the P2P context layer can send one small event to the Redis
pub/sub channel CHANNEL. Chat's admin endpoint /admin/pipeline/stream forwards the channel to the React page.

  - Off unless PIPELINE_VIEW_ENABLED=true: emit() returns at once and builds nothing.
  - Fire and forget: emit() only puts the event into a bounded in-process queue; one background task sends it.
    A full queue, a Redis error or a slow Redis drops the event (logged at most once a minute), so a request is
    never slower and never fails because of the monitor.
  - detail is filtered here: only key names from ALLOWED_KEYS, strings cut at MAX_TEXT characters, lists at
    MAX_ITEMS, the whole event at MAX_EVENT_BYTES. The masked facts JSON (key "facts") is the only free-form object.
  - run_id is the request id (X-Request-ID): Chat already sends it to Knowledge, so both join one run.
  - Nothing is stored: pub/sub keeps no messages, so there is no retention rule to follow.
"""
import asyncio
import json
import logging
import math
import time
from datetime import datetime, timezone

from ff_observability.request_id import get_request_id

CHANNEL = "ff:pipeline:events"
VERSION = 1
GRAPHS = frozenset({"chat", "rag", "context"})
STATES = frozenset({"running", "done", "skipped"})
QUEUE_SIZE = 1000
MAX_TEXT = 120
MAX_ITEMS = 50
MAX_DEPTH = 4
MAX_FACTS_CHARS = 3000
MAX_EVENT_BYTES = 8192
SEND_TIMEOUT_S = 0.5
DROP_LOG_EVERY_S = 60.0

# Every key name a detail may use. Anything else is dropped (never an id, a text, an email or an amount).
ALLOWED_KEYS = frozenset({
    # chat graph
    "passed", "reason", "intent", "cacheable", "tokens", "rewritten", "cache", "valid", "chunks", "stored",
    "status", "language",
    # RAG
    "chars", "model", "dim", "hits", "top", "rank", "cosine", "k", "rows", "title", "section", "vector_rank",
    "vector_cosine", "keyword_rank", "rrf", "access_roles", "unique", "k_const", "best", "min", "pass",
    "sources", "prompt_chars", "input_tokens", "output_tokens", "checks", "name", "ok", "candidates",
    # context layer
    "code", "codes", "kinds", "count", "paid_orders", "on_time", "mismatches_6m", "vendors", "functions",
    "size", "cap", "facts", "attempt", "result", "cached", "source", "trimmed", "error",
})

log = logging.getLogger("ff.pipeline_events")


class _State:
    def __init__(self) -> None:
        self.service = "-"
        self.enabled = False
        self.queue: asyncio.Queue | None = None
        self.task: asyncio.Task | None = None
        self.client = None
        self.captured: list | None = None
        self.dropped = 0
        self.last_drop_log = 0.0


_s = _State()


# ---------------------------------------------------------------- start / stop
async def start(service: str, *, enabled: bool, redis_url: str, client=None) -> None:
    """Called once from the service's lifespan. Off -> nothing is created (no Redis connection).
    client: tests pass a fake with an async publish(channel, message)."""
    await stop()
    _s.service, _s.enabled, _s.captured = service, bool(enabled), None
    if not _s.enabled:
        return
    if client is None:
        import redis.asyncio as redis      # only when the monitor is on
        client = redis.from_url(redis_url, socket_timeout=SEND_TIMEOUT_S, socket_connect_timeout=SEND_TIMEOUT_S)
    _s.client = client
    _s.queue = asyncio.Queue(maxsize=QUEUE_SIZE)
    _s.task = asyncio.create_task(_send_loop(), name="pipeline_events")
    log.info("pipeline_events_started", extra={"channel": CHANNEL})


async def stop() -> None:
    if _s.task is not None:
        _s.task.cancel()
        try:
            await _s.task
        except (asyncio.CancelledError, Exception):
            pass
    if _s.client is not None:
        try:
            await _s.client.aclose()
        except Exception:
            pass
    _s.task, _s.client, _s.queue, _s.enabled = None, None, None, False


def capture(service: str = "test") -> list:
    """Tests: turn the monitor on without Redis; every event is appended to the returned list."""
    _s.service, _s.enabled, _s.captured = service, True, []
    return _s.captured


def reset() -> None:
    """Tests: back to off."""
    _s.enabled, _s.captured, _s.queue = False, None, None


def is_enabled() -> bool:
    return _s.enabled


# ---------------------------------------------------------------- emit
def emit(graph: str, step: str, state: str, *, ms: int | None = None, result: str | None = None,
         detail: dict | None = None, run_id: str | None = None) -> None:
    """Never raises, never waits. No request id ("-") = not a real run = nothing sent."""
    if not _s.enabled:
        return
    try:
        run_id = run_id or get_request_id()
        if run_id in (None, "", "-") or graph not in GRAPHS or state not in STATES:
            return
        event = build_event(graph, step, state, ms=ms, result=result, detail=detail, run_id=run_id)
        if _s.captured is not None:
            _s.captured.append(event)
            return
        if _s.queue is None:
            return
        _s.queue.put_nowait(json.dumps(event, ensure_ascii=False))
    except asyncio.QueueFull:
        _dropped("queue_full")
    except Exception:
        _dropped("build_error")


def build_event(graph: str, step: str, state: str, *, ms, result, detail, run_id: str) -> dict:
    event = {"v": VERSION, "graph": graph, "run_id": str(run_id)[:64], "step": str(step)[:40], "state": state,
             "ms": int(ms) if ms is not None else None, "result": str(result)[:MAX_TEXT] if result else None,
             "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "service": _s.service,
             "detail": clean(detail or {})}
    if len(json.dumps(event, ensure_ascii=False).encode()) > MAX_EVENT_BYTES:
        event["detail"] = {"trimmed": True}
    return event


def clean(value, depth: int = 0):
    """Allow-list filter for detail values (see ALLOWED_KEYS)."""
    if depth > MAX_DEPTH:
        return None
    if value is None or isinstance(value, bool) or isinstance(value, int):
        return value
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else round(value, 6)
    if isinstance(value, str):
        return value[:MAX_TEXT]
    if isinstance(value, (list, tuple)):
        return [clean(v, depth + 1) for v in list(value)[:MAX_ITEMS]]
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if not isinstance(key, str) or key not in ALLOWED_KEYS:
                continue
            out[key] = _facts(item) if key == "facts" else clean(item, depth + 1)
        return out
    return None


def _facts(value):
    """The masked facts JSON exactly as the model gets it (made and masked by P2P's quote_explainer.facts)."""
    if not isinstance(value, dict):
        return None
    text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text) > MAX_FACTS_CHARS:
        return {"too_large": True}
    return json.loads(text)


# ---------------------------------------------------------------- sender
async def _send_loop() -> None:
    while True:
        message = await _s.queue.get()
        try:
            await asyncio.wait_for(_s.client.publish(CHANNEL, message), SEND_TIMEOUT_S)
        except asyncio.CancelledError:
            raise
        except Exception:
            _dropped("redis_error")


def _dropped(reason: str) -> None:
    _s.dropped += 1
    now = time.monotonic()
    if now - _s.last_drop_log >= DROP_LOG_EVERY_S:
        log.warning("pipeline_events_dropped", extra={"count": _s.dropped, "reason": reason})
        _s.dropped, _s.last_drop_log = 0, now
