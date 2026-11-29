"""One interface for sending and reading P2P email; the mode is chosen in app/core/wiring.py.

- SimulatorMailAdapter (MAIL_MODE=simulator, default): for local demos. Since P1.6 (owner decision Q3, 25 Nov)
  every message is a row of the email_messages table, written in the CALLER's transaction, so the change, its
  outbox event and its email are saved together, and the API and the P2P worker (two processes) see the same
  mail. The read-only Mail simulator page shows these rows. Nothing leaves the machine.
- GraphMailAdapter (MAIL_MODE=graph): the shared Outlook mailbox through Microsoft Graph. Not built yet.

Neither adapter commits and neither logs an address (rule 8).
"""
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import EmailMessage

INBOX_LIMIT = 200


class MailAdapter(ABC):
    mode: str

    @abstractmethod
    async def send(self, session: AsyncSession, *, kind: str, to: list[str], subject: str, body: str,
                   cc: list[str] | None = None, from_address: str | None = None,
                   ticket_id: uuid.UUID | None = None, to_user_ids: list[uuid.UUID] | None = None,
                   cc_user_ids: list[uuid.UUID] | None = None,
                   vendor_id: uuid.UUID | None = None) -> EmailMessage: ...

    @abstractmethod
    async def inbox(self, session: AsyncSession, limit: int = INBOX_LIMIT,
                    q: str | None = None) -> list[EmailMessage]: ...


class SimulatorMailAdapter(MailAdapter):
    mode = "simulator"

    async def send(self, session, *, kind, to, subject, body, cc=None, from_address=None, ticket_id=None,
                   to_user_ids=None, cc_user_ids=None, vendor_id=None) -> EmailMessage:
        now = datetime.now(timezone.utc)
        # No "@" in the id: audit events carry it, and they hold nothing that looks like an address.
        message = EmailMessage(message_id=f"sim-{uuid.uuid4()}", direction="out", mail_mode=self.mode,
                               kind=kind, ticket_id=ticket_id, from_address=from_address, to_addresses=list(to),
                               cc_addresses=list(cc or []), to_user_ids=list(to_user_ids or []),
                               cc_user_ids=list(cc_user_ids or []), subject=subject, body=body,
                               vendor_id=vendor_id, status="sent", sent_at=now)   # "sent" to the local inbox at once
        session.add(message)
        await session.flush()
        return message

    async def inbox(self, session, limit=INBOX_LIMIT, q=None) -> list[EmailMessage]:
        query = select(EmailMessage)
        if q and q.strip():       # C1: the subject (RFQ / PO references), or the ticket's number ("rt12" works)
            from app.models import Ticket
            from app.tickets.views import normalise_number
            words = q.strip()[:100]
            like = "%" + words.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            match = EmailMessage.subject.ilike(like, escape="\\")
            number = normalise_number(words)
            if number:
                match = or_(match, EmailMessage.ticket_id.in_(select(Ticket.id).where(Ticket.ticket_number == number)))
            query = query.where(match)
        return list((await session.scalars(query.order_by(EmailMessage.created_at.desc(),
                                                          EmailMessage.id).limit(limit))).all())


class GraphMailAdapter(MailAdapter):
    mode = "graph"

    async def send(self, session, **kwargs) -> EmailMessage:
        raise NotImplementedError("MAIL_MODE=graph (Microsoft Graph) is not built yet; use MAIL_MODE=simulator")

    async def inbox(self, session, limit=INBOX_LIMIT, q=None) -> list[EmailMessage]:
        raise NotImplementedError("MAIL_MODE=graph (Microsoft Graph) is not built yet; use MAIL_MODE=simulator")
