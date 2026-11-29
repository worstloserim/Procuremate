"""C2: the auditor's read-only audit trail (P2P_DESIGN.md sections 8 and 13; owner decision 29 Nov, option A).

  GET /audit/events       search P2P's outbox events (filters: ticket, po, vendor, project, person, date_from,
                          date_to, event_type; before_id + limit for paging). Masked payloads, names from Identity
                          (fail-soft).
  GET /audit/events.csv   the same filters, at most 10,000 rows, formula-safe cells, no-store.

Auditor only (403 for everyone else). Nothing is written and no outbox event is made; the log line audit_search
carries the filter NAMES and the row count, never the values.
"""
import logging
import uuid
from datetime import date

from fastapi import APIRouter, Depends, Query, Response
from ff_auth import UserPrincipal
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.master_data import get_identity
from app.audit import search as AUDIT
from app.clients.identity import IdentityClient
from app.context.builder import people_names
from app.core.auth import auth
from app.db import get_session

log = logging.getLogger("p2p.audit")
router = APIRouter(prefix="/audit", tags=["audit"])
auditor_only = auth.require_role("auditor")


def _filters(ticket: str | None = Query(default=None, max_length=200),
             po: str | None = Query(default=None, max_length=60),
             vendor: str | None = Query(default=None, max_length=40),
             project: str | None = Query(default=None, max_length=40),
             person: uuid.UUID | None = None,
             date_from: date | None = None, date_to: date | None = None,
             event_type: str | None = Query(default=None, max_length=80)) -> AUDIT.Filters:
    return AUDIT.Filters(ticket=ticket, po=po, vendor=vendor, project=project, person=person,
                         date_from=date_from, date_to=date_to, event_type=event_type)


@router.get("/events")
async def audit_events(f: AUDIT.Filters = Depends(_filters), before_id: int | None = Query(default=None, ge=1),
                       limit: int = Query(default=AUDIT.PAGE_SIZE, ge=1, le=AUDIT.MAX_PAGE),
                       user: UserPrincipal = Depends(auditor_only),
                       session: AsyncSession = Depends(get_session),
                       identity: IdentityClient = Depends(get_identity)) -> dict:
    result = await AUDIT.search(session, f, before_id=before_id, limit=limit)
    ids = AUDIT.people_in(result["events"])
    names = await people_names(identity) if ids else {}
    result["names"] = {i: names[i] for i in ids if i in names}
    log.info("audit_search", extra={"filters": f.used(), "rows": len(result["events"]), "export": False})
    return result


@router.get("/events.csv")
async def audit_events_csv(f: AUDIT.Filters = Depends(_filters), user: UserPrincipal = Depends(auditor_only),
                           session: AsyncSession = Depends(get_session)) -> Response:
    text, rows = await AUDIT.csv_text(session, f)
    log.info("audit_search", extra={"filters": f.used(), "rows": rows, "export": True})
    return Response(text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="p2p_audit_events.csv"',
                             "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                             "X-Row-Limit": str(AUDIT.CSV_LIMIT)})
