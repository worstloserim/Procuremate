"""Mail simulator page (owner decision Q3, 25 Nov; docs/P2P_DESIGN.md section 11).

  GET  /mail/simulator/messages         the latest emails, sent and received (newest first). Read only.
                                        C1: q= searches subject and ticket number.
  POST /mail/simulator/messages/{id}/dismiss  C1: a received email with no ticket, with a reason (finance agents).
                                        Roles: finance agents, data admin, finance admin and auditor.
  POST /mail/simulator/vendor-replies   P2.2: add a simulated vendor reply to an RFQ (multipart form: reference
                                        "RT0000012 / V0003", from_address, text and/or one PDF). Roles: finance
                                        agents and procurement (owner decision B3, 27 Nov). Real Outlook comes later.
                                        P2.5: the reference "PO/2026-27/00001 / RT0000012" adds a reply to a PO
                                        (the vendor's delivery date, app/supervisor/po_replies.py).
                                        P3.1: the form field kind = quote | po_reply | delivery_invoice picks
                                        the email type (left out: from the reference, as before). delivery_invoice
                                        = "delivered, invoice attached" (app/supervisor/invoices.py).

Only with MAIL_MODE=simulator (otherwise 404: real mail is read in Outlook).
After the reply is saved, the API tries to read it once in the background (B6); the P2P worker reads anything
left. Both lock the same quote_read row (SKIP LOCKED), so a reply is never read twice.
"""
import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from ff_auth import UserPrincipal
from ff_observability.request_id import get_request_id
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.master_data import get_identity
from app.clients.identity import IdentityClient
from app.core.auth import auth
from app.core.wiring import get_mail_adapter
from app.db import get_session
from app.mail.adapter import INBOX_LIMIT
from app.models import EmailAttachment, EmailMessage, Ticket
from app.settings import get_settings
from app.mail import inbound as IN
from app.supervisor import invoices as INVOICES
from app.supervisor import po_replies as PO_REPLIES
from app.supervisor import quotes as QUOTES
from app.tools.errors import commit_or_keep

router = APIRouter(prefix="/mail", tags=["mail"])
MAIL_READERS = ("finance_support_agent", "data_admin", "finance_admin", "auditor")
REPLY_WRITERS = ("finance_support_agent", "procurement")
MAX_REPLY_TEXT = 50_000


def message_view(m: EmailMessage, ticket_numbers: dict, files: dict) -> dict:
    return {"id": str(m.id), "message_id": m.message_id, "kind": m.kind, "status": m.status, "mail_mode": m.mail_mode,
            "direction": m.direction, "ticket_number": ticket_numbers.get(m.ticket_id), "from": m.from_address,
            "to": m.to_addresses, "cc": m.cc_addresses, "subject": m.subject, "body": m.body,
            "flags": sorted(k for k, v in (m.flags or {}).items() if v),
            "attachments": [{"file_name": a.file_name, "size_bytes": a.size_bytes, "stored": a.stored,
                             "problem": a.problem} for a in files.get(m.id, [])],
            "created_at": m.created_at.isoformat() if m.created_at else None,
            "sent_at": m.sent_at.isoformat() if m.sent_at else None,
            # C1: an inbound email with no ticket can be dismissed with a reason (finance agents)
            "dismissed": m.dismissed_at is not None, "dismiss_reason": m.dismiss_reason,
            "can_dismiss": m.direction == "in" and m.ticket_id is None and m.dismissed_at is None}


def _simulator_only() -> None:
    if get_mail_adapter().mode != "simulator":
        raise HTTPException(404, "The mail simulator is off (MAIL_MODE is not simulator).")


@router.get("/simulator/messages")
async def simulator_messages(limit: int = Query(default=50, ge=1, le=INBOX_LIMIT),
                             q: str | None = Query(default=None, max_length=100),
                             user: UserPrincipal = Depends(auth.require_role(*MAIL_READERS)),
                             session: AsyncSession = Depends(get_session)) -> dict:
    """C1: q= searches the subject (RFQ and PO references, e.g. "PO/2026-27/00001") and the ticket number."""
    _simulator_only()
    messages = await get_mail_adapter().inbox(session, limit, q)
    ids = {m.ticket_id for m in messages if m.ticket_id}
    numbers = {}
    if ids:
        numbers = dict((await session.execute(select(Ticket.id, Ticket.ticket_number)
                                              .where(Ticket.id.in_(ids)))).all())
    files: dict = {}
    with_files = [m.id for m in messages]       # P2.5: outgoing PO emails show their PDF too (name and size only)
    if with_files:
        for a in (await session.scalars(select(EmailAttachment).where(EmailAttachment.email_id.in_(with_files)))).all():
            files.setdefault(a.email_id, []).append(a)
    return {"messages": [message_view(m, numbers, files) for m in messages]}


class DismissBody(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


@router.post("/simulator/messages/{email_id}/dismiss")
async def dismiss_message(email_id: uuid.UUID, body: DismissBody,
                          user: UserPrincipal = Depends(auth.require_role("finance_support_agent")),
                          session: AsyncSession = Depends(get_session)) -> dict:
    """C1: dismiss a received email that belongs to no ticket (with a reason). The email is kept."""
    _simulator_only()
    return await commit_or_keep(session, INVOICES.dismiss_unlinked(session, user.user_id, email_id, body.reason))


def get_quote_reader():
    """The background read (B6). Tests replace it, because their data is in a rolled-back transaction."""
    return QUOTES.read_now


def get_po_reply_reader():
    """P2.5: the background read of a reply to a PO email (tests replace it, as above)."""
    return PO_REPLIES.read_now


def get_invoice_reader():
    """P3.1: the background read of a delivery + invoice email (tests replace it, as above)."""
    return INVOICES.read_now


@router.post("/simulator/vendor-replies", status_code=201)
async def add_vendor_reply(background: BackgroundTasks,
                           reference: Annotated[str, Form(min_length=1, max_length=80)],
                           from_address: Annotated[str, Form(min_length=3, max_length=254)],
                           text: Annotated[str, Form(max_length=MAX_REPLY_TEXT)] = "",
                           pdf: Annotated[UploadFile | None, File()] = None,
                           kind: Annotated[Literal["quote", "po_reply", "delivery_invoice"] | None, Form()] = None,
                           user: UserPrincipal = Depends(auth.require_role(*REPLY_WRITERS)),
                           session: AsyncSession = Depends(get_session),
                           identity: IdentityClient = Depends(get_identity),
                           read_now=Depends(get_quote_reader), read_po_now=Depends(get_po_reply_reader),
                           read_invoice_now=Depends(get_invoice_reader)) -> dict:
    _simulator_only()
    upload = None
    if pdf is not None and pdf.filename:
        limit = get_settings().quote_pdf_max_mb * 1024 * 1024
        raw = await pdf.read(limit + 1)            # one byte more than allowed is enough to refuse it
        upload = (pdf.filename, pdf.content_type or "", raw)
    request_id = get_request_id()
    if kind == "delivery_invoice":                 # P3.1: the vendor says it is delivered, with the invoice
        result = await commit_or_keep(session, INVOICES.receive_invoice(
            session, user_id=user.user_id, reference_text=reference, from_address=from_address, text=text,
            pdf=upload, request_id=request_id, identity=identity))
        if result["created"] and result["invoice_status"] == "reading":
            background.add_task(read_invoice_now, uuid.UUID(result["email_id"]), request_id)
        return result
    if kind == "po_reply" or (kind is None and IN.find_po_reference(reference)):   # P2.5: a reply to the PO
        result = await commit_or_keep(session, PO_REPLIES.receive_po_reply(
            session, user_id=user.user_id, reference_text=reference, from_address=from_address, text=text,
            pdf=upload, request_id=request_id))
        if result["created"]:
            background.add_task(read_po_now, uuid.UUID(result["email_id"]), request_id)
        return result
    result = await commit_or_keep(session, QUOTES.receive_reply(
        session, user_id=user.user_id, reference=reference, from_address=from_address, text=text, pdf=upload,
        request_id=request_id))
    if result["created"]:
        background.add_task(read_now, uuid.UUID(result["email_id"]), request_id)
    return result
