"""Exact token usage and cost of every model call (P2P_DESIGN section 10, middleware "token and cost log").

Rules:
- Only numbers the provider returned are stored. Nothing is estimated; no usage -> NULL ("usage_missing").
- One row per attempt, failed fallback attempts too (success true/false).
- A request (or a background job) opens a usage context: who, which request, which role group.
  Rows are kept in memory and saved with the answer in the same commit (add_to), or, for whatever is left,
  in their own short session when the context closes. Logging usage can never fail the user's request.
- Every row also becomes an "llm_usage" log line; telemetry.py turns it into the ff_llm_usage_* metrics.

The same file is in knowledge (app/usage.py), with SERVICE = "knowledge".
"""
import logging
import time
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import LlmUsage
from app.settings import get_settings

SERVICE = "chat"
log = logging.getLogger(f"{SERVICE}.usage")


@dataclass(frozen=True)
class Usage:
    """What the provider's response said. None = the provider did not return it."""
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cached_prompt_tokens: int | None = None


@dataclass
class _Context:
    request_id: str | None
    user_id: uuid.UUID | None
    role: str | None
    rows: list[LlmUsage] = field(default_factory=list)


_context: ContextVar[_Context | None] = ContextVar("ff_usage_context", default=None)
_step: ContextVar[str] = ContextVar("ff_usage_step", default="unknown")


def role_group(principal) -> str | None:
    """Sorted role keys, comma separated: the same role group the answer cache uses."""
    keys = sorted(getattr(principal, "role_keys", ()) or ())
    return ",".join(keys) or None


@contextmanager
def step(name: str):
    """Name the pipeline step for every model call made inside (contextualize, classify, generate ...)."""
    token = _step.set(name)
    try:
        yield
    finally:
        _step.reset(token)


def current_step() -> str:
    """The step named by step() (P4.2: the guard-block metric uses it)."""
    return _step.get()


def cost_inr(provider: str, model: str, usage: Usage) -> float | None:
    """(prompt - cached) * input + cached * cached_input + completion * output, prices per 1M tokens.
    Local Ollama models cost 0. No usage numbers, or no price for the model -> None (never a guess)."""
    if usage.prompt_tokens is None or usage.completion_tokens is None:
        return None
    if provider == "ollama":
        return 0.0
    price = get_settings().llm_prices_inr.get(model)
    if not price or price.get("input") is None or price.get("output") is None:
        return None
    cached = usage.cached_prompt_tokens or 0
    cached_price = price.get("cached_input", price["input"])
    return ((usage.prompt_tokens - cached) * price["input"] + cached * cached_price
            + usage.completion_tokens * price["output"]) / 1_000_000


def _money(value: float | None) -> Decimal | None:
    return None if value is None else Decimal(str(round(value, 6)))


def record(provider: str, model: str, usage: Usage, *, success: bool, latency_ms: int | None,
           step_name: str | None = None) -> LlmUsage:
    """Token and cost log for one attempt. Returns the row (the output check may still mark it failed)."""
    ctx = _context.get()
    cost = cost_inr(provider, model, usage)
    row = LlmUsage(
        request_id=ctx.request_id if ctx else None, user_id=ctx.user_id if ctx else None,
        role=ctx.role if ctx else None, service=SERVICE, step=step_name or _step.get(),
        provider=provider, model=model, prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens, total_tokens=usage.total_tokens,
        cached_prompt_tokens=usage.cached_prompt_tokens, success=success, latency_ms=latency_ms,
        cost_inr=_money(cost),
    )
    if ctx is not None:
        ctx.rows.append(row)
    log.info("llm_usage", extra={
        "service": SERVICE, "step": row.step, "provider": provider, "model": model,
        "prompt_tokens": usage.prompt_tokens, "completion_tokens": usage.completion_tokens,
        "cached_prompt_tokens": usage.cached_prompt_tokens, "success": success, "cost_inr": cost,
        "usage_missing": success and usage.prompt_tokens is None,
    })
    return row


def mark_failed(row: LlmUsage) -> None:
    """The output check rejected the answer (for example empty): tokens were still spent."""
    row.success = False


def saved(model_label: str | None, tokens: int | None, cost: float | None) -> None:
    """A cache hit: the generate call that is not needed this time (its tokens and cost were stored
    with the cached answer). Old cache entries have no numbers: NULL."""
    ctx = _context.get()
    provider, _, model = (model_label or "cache:unknown").partition(":")
    row = LlmUsage(
        request_id=ctx.request_id if ctx else None, user_id=ctx.user_id if ctx else None,
        role=ctx.role if ctx else None, service=SERVICE, step="cache_hit", provider="cache",
        model=model or provider, success=True, latency_ms=None, tokens_saved=tokens,
        cost_saved_inr=_money(cost),
    )
    if ctx is not None:
        ctx.rows.append(row)
    log.info("llm_tokens_saved", extra={"role": row.role or "-", "model": row.model,
                                        "tokens_saved": tokens, "cost_saved_inr": cost})


async def add_to(session: AsyncSession) -> None:
    """Save the collected rows in the caller's transaction (inside a savepoint: a usage problem
    never stops the answer from being saved)."""
    ctx = _context.get()
    if ctx is None or not ctx.rows:
        return
    rows, ctx.rows = ctx.rows, []
    try:
        async with session.begin_nested():
            session.add_all(rows)
    except Exception as error:
        log.warning("usage_save_failed", extra={"error_type": type(error).__name__, "rows": len(rows)})


@asynccontextmanager
async def context(user_id: uuid.UUID | None, role: str | None, request_id: str | None,
                  session_factory: Callable | None = None):
    """Usage context for one request or background job. Rows not saved by add_to() are written
    in their own session when it closes."""
    ctx = _Context(None if request_id in (None, "-") else request_id, user_id, role)
    token = _context.set(ctx)
    try:
        yield ctx
    finally:
        try:
            _context.reset(token)
        except ValueError:  # closed in another context (streaming generator): nothing to reset
            pass
        if ctx.rows:
            await _write(ctx.rows, session_factory)


async def _write(rows: list[LlmUsage], session_factory: Callable | None) -> None:
    started = time.perf_counter()
    try:
        if session_factory is None:
            from app.db import SessionLocal  # late import: tests pass their own factory
            session_factory = SessionLocal
        async with session_factory() as session:
            session.add_all(rows)
            await session.commit()
    except Exception as error:
        log.warning("usage_save_failed", extra={"error_type": type(error).__name__, "rows": len(rows),
                                                "ms": round((time.perf_counter() - started) * 1000)})


# ---------------------------------------------------------------- report (GET /admin/usage)
_TOTALS = """
    count(*) FILTER (WHERE provider <> 'cache')                          AS calls,
    count(*) FILTER (WHERE provider <> 'cache' AND NOT success)          AS failed_calls,
    count(*) FILTER (WHERE provider = 'cache')                           AS cache_hits,
    coalesce(sum(prompt_tokens), 0)                                      AS prompt_tokens,
    coalesce(sum(completion_tokens), 0)                                  AS completion_tokens,
    coalesce(sum(total_tokens), 0)                                       AS total_tokens,
    coalesce(sum(cached_prompt_tokens), 0)                               AS cached_prompt_tokens,
    coalesce(sum(tokens_saved), 0)                                       AS tokens_saved,
    coalesce(sum(cost_inr), 0)                                           AS cost_inr,
    coalesce(sum(cost_saved_inr), 0)                                     AS cost_saved_inr,
    count(*) FILTER (WHERE provider <> 'cache' AND success AND prompt_tokens IS NULL) AS usage_missing,
    count(*) FILTER (WHERE provider <> 'cache' AND prompt_tokens IS NOT NULL AND cost_inr IS NULL) AS cost_missing,
    count(*) FILTER (WHERE provider <> 'cache' AND success AND request_id IS NOT NULL AND EXISTS (
        SELECT 1 FROM llm_usage f WHERE f.request_id = llm_usage.request_id AND f.step = llm_usage.step
          AND NOT f.success AND f.provider <> 'cache' AND f.created_at <= llm_usage.created_at
          AND f.id <> llm_usage.id))                                     AS fallbacks
"""
_WHERE = "WHERE created_at >= :start AND created_at < :end"
_GROUPS = {  # name: (columns to select, columns to group by)
    "by_day": ("to_char(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD') AS day", "day"),
    "by_step": ("step", "step"),
    "by_model": ("provider, model", "provider, model"),
}


def _clean(row) -> dict:
    out = {}
    for key, value in dict(row).items():
        out[key] = round(float(value), 6) if isinstance(value, Decimal) else value
    return out


def missing_prices(chain: list[tuple[str, str]]) -> list[str]:
    """C0: hosted models in a fallback chain with no input/output price in LLM_PRICES_INR. Their cost would be
    NULL (never a silent 0), so the startup log and the Usage & cost page name them. Ollama is free."""
    prices = get_settings().llm_prices_inr
    out = []
    for provider, model in chain:
        price = prices.get(model) or {}
        if provider != "ollama" and (price.get("input") is None or price.get("output") is None) and model not in out:
            out.append(model)
    return out


async def earliest_day(session: AsyncSession) -> date | None:
    """C0 "all time": the first UTC day with a usage row (None = no rows)."""
    first = await session.scalar(text("SELECT min(created_at) FROM llm_usage"))
    return first.astimezone(timezone.utc).date() if first else None


async def report(session: AsyncSession, start: date, end: date) -> dict:
    """Exact totals from llm_usage between two dates (both included, UTC days)."""
    params = {"start": datetime.combine(start, dtime.min, timezone.utc),
              "end": datetime.combine(end + timedelta(days=1), dtime.min, timezone.utc)}
    totals = (await session.execute(text(f"SELECT {_TOTALS} FROM llm_usage {_WHERE}"), params)).mappings().one()
    result = {"service": SERVICE, "from": start.isoformat(), "to": end.isoformat(), "timezone": "UTC",
              "totals": _clean(totals)}
    for name, (columns, keys) in _GROUPS.items():
        rows = (await session.execute(text(
            f"SELECT {columns}, {_TOTALS} FROM llm_usage {_WHERE} GROUP BY {keys} ORDER BY {keys}"
        ), params)).mappings().all()
        result[name] = [_clean(r) for r in rows]
    return result


async def purge(session: AsyncSession, now: datetime, *, dry_run: bool = False) -> int:
    """Retention: rows older than LLM_USAGE_RETENTION_MONTHS (design section 10)."""
    params = {"now": now, "months": get_settings().llm_usage_retention_months}
    condition = "created_at < CAST(:now AS timestamptz) - make_interval(months => :months)"
    if dry_run:
        return await session.scalar(text(f"SELECT count(*) FROM llm_usage WHERE {condition}"), params) or 0
    return (await session.execute(text(f"DELETE FROM llm_usage WHERE {condition}"), params)).rowcount or 0
