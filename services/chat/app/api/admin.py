"""Retention policy view (design: /admin/retention-policies). Values come from settings."""
from fastapi import APIRouter, Depends
from ff_auth import UserPrincipal

from app.core.auth import auth
from app.settings import get_settings

router = APIRouter(tags=["admin"])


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
    ]}
