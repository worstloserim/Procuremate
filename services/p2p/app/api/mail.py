"""Mail simulator page, read only (owner decision Q3, 25 Nov; docs/P2P_DESIGN.md section 11).

  GET /mail/simulator/messages   the latest emails P2P "sent" (newest first)

Only with MAIL_MODE=simulator (otherwise 404: real mail is read in Outlook). Roles: finance agents, data admin,
finance admin and auditor (admins who follow tickets or check the record). Read only, so no outbox event.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from ff_auth import UserPrincipal
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import auth
from app.core.wiring import get_mail_adapter
from app.db import get_session
from app.mail.adapter import INBOX_LIMIT
from app.models import EmailMessage, Ticket

router = APIRouter(prefix="/mail", tags=["mail"])
MAIL_READERS = ("finance_support_agent", "data_admin", "finance_admin", "auditor")


def message_view(m: EmailMessage, ticket_numbers: dict) -> dict:
    return {"message_id": m.message_id, "kind": m.kind, "status": m.status, "mail_mode": m.mail_mode,
            "ticket_number": ticket_numbers.get(m.ticket_id), "from": m.from_address, "to": m.to_addresses,
            "cc": m.cc_addresses, "subject": m.subject, "body": m.body,
            "created_at": m.created_at.isoformat() if m.created_at else None,
            "sent_at": m.sent_at.isoformat() if m.sent_at else None}


@router.get("/simulator/messages")
async def simulator_messages(limit: int = Query(default=50, ge=1, le=INBOX_LIMIT),
                             user: UserPrincipal = Depends(auth.require_role(*MAIL_READERS)),
                             session: AsyncSession = Depends(get_session)) -> dict:
    mail = get_mail_adapter()
    if mail.mode != "simulator":
        raise HTTPException(404, "The mail simulator is off (MAIL_MODE is not simulator).")
    messages = await mail.inbox(session, limit)
    ids = {m.ticket_id for m in messages if m.ticket_id}
    numbers = {}
    if ids:
        numbers = dict((await session.execute(select(Ticket.id, Ticket.ticket_number)
                                              .where(Ticket.id.in_(ids)))).all())
    return {"messages": [message_view(m, numbers) for m in messages]}
