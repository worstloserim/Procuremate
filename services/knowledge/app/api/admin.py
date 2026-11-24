"""Knowledge's own exact token usage (embeddings), from its llm_usage table. Chat's /admin/usage adds it
as the "knowledge" section; Chat cannot read this database itself (design rule 1)."""
from datetime import date, datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from ff_auth import UserPrincipal
from sqlalchemy.ext.asyncio import AsyncSession

from app import usage
from app.core.auth import auth
from app.db import get_session

router = APIRouter(tags=["admin"])
MAX_DAYS = 400


@router.get("/admin/usage")
async def usage_report(
    start: date | None = Query(default=None, alias="from", description="first day (UTC), default today"),
    end: date | None = Query(default=None, alias="to", description="last day (UTC, included), default today"),
    user: UserPrincipal = Depends(auth.require_role("finance_admin", "auditor")),  # read-only view
    session: AsyncSession = Depends(get_session),
) -> dict:
    today = datetime.now(timezone.utc).date()
    start, end = start or today, end or today
    if end < start:
        raise HTTPException(422, "'to' must not be before 'from'.")
    if (end - start).days > MAX_DAYS:
        raise HTTPException(422, f"At most {MAX_DAYS} days per report.")
    return await usage.report(session, start, end)
