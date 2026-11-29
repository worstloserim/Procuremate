"""Admin views: retention policies (design: /admin/retention-policies) and exact token usage (/admin/usage)."""
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from ff_auth import UserPrincipal
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import wiring
from app.core.auth import auth
from app.db import get_session
from app.llm import usage
from app.settings import get_settings

router = APIRouter(tags=["admin"])
MAX_DAYS = 400  # one report covers at most about 13 months (the retention period)


@router.get("/admin/retention-policies")
async def retention_policies(
    user: UserPrincipal = Depends(auth.require_role("finance_admin", "auditor")),
) -> dict:
    s = get_settings()
    return {"policies": [
        {"what": "chat", "rule": f"archived after {s.archive_after_days} days without a message",
         "setting": "ARCHIVE_AFTER_DAYS", "value": s.archive_after_days},
        {"what": "archived chat", "rule": f"moved to cold storage {s.cold_after_days} days after archiving",
         "setting": "COLD_AFTER_DAYS", "value": s.cold_after_days},
        {"what": "cached answer", "rule": f"removed after {s.cache_idle_days} days unused, "
                                          f"max {s.cache_max_entries_per_scope} per role group",
         "setting": "CACHE_IDLE_DAYS", "value": s.cache_idle_days},
        {"what": "chat memory", "rule": f"a summary every {s.summary_every_messages} messages",
         "setting": "SUMMARY_EVERY_MESSAGES", "value": s.summary_every_messages},
        {"what": "sent events (outbox)", "rule": f"removed {s.outbox_purge_days} days after sending",
         "setting": "OUTBOX_PURGE_DAYS", "value": s.outbox_purge_days},
        {"what": "token usage records (llm_usage, chat and knowledge)",
         "rule": f"removed {s.llm_usage_retention_months} months after the call",
         "setting": "LLM_USAGE_RETENTION_MONTHS", "value": s.llm_usage_retention_months},
    ]}


def _period(start: date | None, end: date | None) -> tuple[date, date]:
    today = datetime.now(timezone.utc).date()
    start, end = start or today, end or today
    if end < start:
        raise HTTPException(422, "'to' must not be before 'from'.")
    if (end - start).days > MAX_DAYS:
        raise HTTPException(422, f"At most {MAX_DAYS} days per report.")
    return start, end


def chain_models() -> list[tuple[str, str]]:
    """Every model the provider may call (light and heavy chains, plus the local fallback)."""
    s = get_settings()
    chain = [("groq", s.groq_light_model), ("groq", s.groq_heavy_model)]
    return chain + ([("ollama", s.ollama_chat_model)] if s.ollama_chat_model else [])


@router.get("/admin/usage")
async def usage_report(
    start: date | None = Query(default=None, alias="from", description="first day (UTC), default today"),
    end: date | None = Query(default=None, alias="to", description="last day (UTC, included), default today"),
    all_time: bool = Query(default=False, alias="all", description="C0: every stored row (from the first day)"),
    # C0: the Usage & cost page is for finance admins and data admins; auditors keep their read-only view
    user: UserPrincipal = Depends(auth.require_role("finance_admin", "data_admin", "auditor")),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Exact totals from the llm_usage table (not from Prometheus): calls, failures, fallbacks, tokens, saved,
    cost, by day, step and model. Knowledge's own numbers (embeddings) come from Knowledge's /admin/usage.
    price_missing (C0): models of the fallback chains with no price in LLM_PRICES_INR (their cost is NULL)."""
    if all_time:
        today = datetime.now(timezone.utc).date()
        start, end = await usage.earliest_day(session) or today, today
    else:
        start, end = _period(start, end)
    result = await usage.report(session, start, end)
    result["all_time"] = all_time
    result["price_missing"] = usage.missing_prices(chain_models())
    knowledge = await wiring.pipeline.knowledge.usage(user.token, start, end, all_time=all_time)
    result["knowledge"] = knowledge if knowledge is not None else "unavailable"
    return result
