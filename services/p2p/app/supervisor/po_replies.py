"""Supervisor, stage 8 part 2: the vendor's delivery date for a PO (docs/P2P_DESIGN.md sections 4 stage 8, 6, 7,
12; Batch P2.5, owner decisions 28 Nov). Plain rules; the one AI step is app/agents/po_date_reader.py.

  receive_po_reply()  Mail tool, inbound (simulator). Reference "PO/... / RT...": the RT number finds the ticket and
                      THIS ticket's PO number must be in the reference. Sender rule, bank-details masking and PDF
                      checks as for quotes (a PDF with bank details is not stored). One po_replies row and one
                      po_reply_read job.
  run_one()           the P2P worker (and the API's background try):
                        po_reply_read       read the date (Chat /internal/llm/json, step p2p_po_date_read, light
                                            model), then: on or before Deliver by -> confirmed; later -> stored,
                                            Deliver by unchanged (the penalty still counts from it), work note and
                                            agent email; no date or unclear -> ONE email to the vendor asking for a
                                            calendar date (agent in CC); injection / unreadable -> needs review.
                        po_vendor_reminder  24 h after the PO, no date yet -> one reminder to the vendor (agent CC)
                        po_agent_alert      48 h after the PO, no date yet -> email and work note to the agent
  set_date()          the assigned agent sets the date with a reason (owner decision Q5), source agent.
Requester (owner decisions Q3, Q4): once a date is stored, one customer note "Your order for RT... is expected by
<date>; it may take up to <grace days> more days. Thank you for your patience." No vendor name, no amounts; the
grace-days part is left out when the PO has 0 grace days.
Lock order: reminder -> purchase order -> ticket. Nothing here commits except read_now().
"""
import asyncio
import logging
import uuid
from datetime import date, datetime, timedelta, timezone

from ff_observability.request_id import set_request_id
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.po_date_reader import DateResult, PoDateReader
from app.clients.chat import ChatClient
from app.clients.identity import IdentityClient, IdentityUnavailable
from app.core.wiring import get_store
from app.events.publisher import publish
from app.mail import inbound as IN
from app.masterdata import fields as F
from app.masterdata import settings_data as C
from app.models import EmailAttachment, EmailMessage, PoReply, PurchaseOrder, Reminder, Ticket, Vendor
from app.settings import Settings, get_settings
from app.supervisor import quotes as QUOTES
from app.supervisor import rfq as RFQ
from app.tickets import views as V
from app.tools import mail as MAIL
from app.tools import ticket as T
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.po_replies")

KINDS = ("po_reply_read", "po_vendor_reminder", "po_agent_alert")
PO_TIMERS = ("po_vendor_reminder", "po_agent_alert")
PO_REPLY = "po_reply"
MAX_REASON = 500
DONE = ("confirmed", "later")
# Flags that need a person; with these the vendor is NOT asked for the date (the model did not see it all).
REVIEW_FLAGS = ("instruction_text_found", "blocked_text", "text_cut", "no_text", "pdf_encrypted",
                "pdf_too_many_pages", "pdf_unreadable", "pdf_no_text", "read_failed", "unreadable_answer")
FLAG_TEXT = {**QUOTES.FLAG_TEXT, "bank_details_sent": "the vendor sent bank details: they were removed and not "
                                                       "stored; bank details are never accepted by email"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def day(d: date) -> str:
    return d.strftime("%d %b %Y")


def reference(po: PurchaseOrder, ticket: Ticket) -> str:
    return f"{po.po_number} / {ticket.ticket_number}"


async def _po(session: AsyncSession, po_id: uuid.UUID, *, lock: bool = False) -> PurchaseOrder:
    query = select(PurchaseOrder).where(PurchaseOrder.id == po_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(query)


# ---------------------------------------------------------------- receive (Mail tool, inbound)
def _refuse(session, status: int, code: str, message: str, *, by, ticket_number=None) -> PurchaseError:
    publish(session, "p2p.vendor_reply_refused", reason=code, kind=PO_REPLY, ticket_number=ticket_number, by=str(by))
    log.info("vendor_reply_refused", extra={"reason": code})
    return PurchaseError(status, code, message, keep=True)


async def receive_po_reply(session: AsyncSession, *, user_id: uuid.UUID, reference_text: str, from_address: str,
                           text: str | None, pdf: tuple[str, str, bytes] | None, request_id: str,
                           now: datetime | None = None, settings: Settings | None = None) -> dict:
    settings, now = settings or get_settings(), now or _now()
    message_id = f"sim-in-{request_id}"
    existing = await session.scalar(select(EmailMessage).where(EmailMessage.message_id == message_id))
    if existing is not None:
        return {**await _reply_view(session, existing), "created": False}
    found = IN.find_po_reference(reference_text)
    if found is None:
        raise _refuse(session, 422, "reference_not_found", "Give the PO reference as it is in the PO subject, for "
                                                           "example PO/2026-27/00001 / RT0000012.", by=user_id)
    po_number, number = found
    ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == number))
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == ticket.id)
                              .with_for_update().execution_options(populate_existing=True)) if ticket else None
    if po is None or po.po_number.upper() != po_number.upper():
        raise _refuse(session, 404, "unknown_po_reference", f"There is no purchase order {po_number} on {number}.",
                      by=user_id, ticket_number=number)
    if ticket.status in T.CLOSED:
        raise _refuse(session, 409, "closed_reference", f"Ticket {number} is closed; replies are no longer accepted.",
                      by=user_id, ticket_number=number)
    vendor = await session.get(Vendor, po.vendor_id)
    if not IN.sender_ok(from_address, vendor.quote_email, settings.public_domains()):
        raise _refuse(session, 422, "sender_not_registered", f"The sender is not the registered quote email of "
                                                             f"{vendor.vendor_code} (Data admin > Vendors).",
                      by=user_id, ticket_number=number)
    body = IN.clean_text(text)
    if not body and pdf is None:
        raise PurchaseError(422, "empty_reply", "Paste the email text or attach the PDF.")
    pdf_result, raw = None, None
    if pdf is not None:
        file_name, _, raw = pdf
        try:
            IN.check_pdf(raw, file_name=file_name, max_mb=settings.quote_pdf_max_mb)
        except IN.PdfRefused as refused:
            raise _refuse(session, 413 if refused.code == "file_too_large" else 422, refused.code, str(refused),
                          by=user_id, ticket_number=number) from None
        pdf_result = await asyncio.to_thread(IN.read_pdf, raw, max_pages=settings.quote_pdf_max_pages)
    body, bank_in_body = IN.mask_bank_details(body)
    pdf_text, bank_in_pdf = IN.mask_bank_details(pdf_result.text) if pdf_result else ("", False)
    flags = {}
    if bank_in_body or bank_in_pdf:
        flags["bank_details_sent"] = True
    if pdf_result and pdf_result.problem:
        flags[f"pdf_{pdf_result.problem}"] = True

    ticket = await session.scalar(select(Ticket).where(Ticket.id == ticket.id).with_for_update()
                                  .execution_options(populate_existing=True))
    sent = await session.get(EmailMessage, po.email_id) if po.email_id else None
    mailbox = await C.get_value(session, C.MAILBOX)
    email = EmailMessage(message_id=message_id, direction="in", mail_mode="simulator", kind=PO_REPLY,
                         ticket_id=ticket.id, from_address=from_address.strip(),
                         to_addresses=[a for a in [(mailbox or {}).get("address")] if a],
                         subject=f"Re: Purchase order {reference(po, ticket)}", body=body, status="received",
                         vendor_id=vendor.id, in_reply_to=sent.message_id if sent else None, received_by=user_id,
                         flags=flags, sent_at=now)
    session.add(email)
    await session.flush()
    if pdf_result is not None:
        keep_file = not bank_in_pdf                      # a PDF with bank details is not stored
        key = f"po-replies/{number}/{email.id}.pdf" if keep_file else None
        if keep_file:
            await get_store().put(key, raw)
        session.add(EmailAttachment(email_id=email.id, file_name=IN.clean_text(pdf[0])[:200] or "reply.pdf",
                                    content_type="application/pdf", size_bytes=pdf_result.size,
                                    sha256=pdf_result.sha256, pages=pdf_result.pages, extracted_text=pdf_text or None,
                                    problem=pdf_result.problem, stored=keep_file, storage_key=key))
    reply = PoReply(po_id=po.id, email_id=email.id, status="reading", flags=flags)
    session.add(reply)
    session.add(Reminder(kind="po_reply_read", ticket_id=ticket.id, email_id=email.id, po_id=po.id, seq=1,
                         due_at=now))
    publish(session, "p2p.po_reply_received", message_id=message_id, mail_mode="simulator",
            ticket_number=number, po_number=po.po_number, vendor_code=vendor.vendor_code, has_text=bool(body),
            attachment_sha256=[pdf_result.sha256] if pdf_result else [], flags=QUOTES.flag_list(flags),
            received_by=str(user_id))
    log.info("po_reply_received", extra={"ticket": number, "has_pdf": pdf_result is not None})
    await session.flush()
    return {**await _reply_view(session, email), "created": True}


async def _reply_view(session: AsyncSession, email: EmailMessage) -> dict:
    reply = await session.scalar(select(PoReply).where(PoReply.email_id == email.id))
    po = await session.get(PurchaseOrder, reply.po_id)
    ticket = await session.get(Ticket, email.ticket_id)
    vendor = await session.get(Vendor, po.vendor_id)
    return {"message_id": email.message_id, "email_id": str(email.id), "ticket_number": ticket.ticket_number,
            "po_number": po.po_number, "vendor_code": vendor.vendor_code, "kind": PO_REPLY,
            "reply_status": reply.status, "flags": QUOTES.flag_list(email.flags)}


async def read_now(email_id: uuid.UUID, request_id: str | None) -> None:
    """The API's one try right after the reply is saved; the worker picks up anything left. Never raises."""
    from app.db import SessionLocal
    if request_id:
        set_request_id(request_id)
    try:
        async with SessionLocal() as session:
            reminder = (await session.execute(select(Reminder.id, Reminder.po_id).where(
                Reminder.email_id == email_id, Reminder.kind == "po_reply_read", Reminder.status == "due"))).first()
            if reminder is not None:
                await run_one(session, reminder.id, reminder.po_id, "po_reply_read", _now(), get_settings())
                await session.commit()
    except Exception:
        log.exception("po_reply_read_now_failed")


# ---------------------------------------------------------------- the date is known
def expected_note(ticket: Ticket, when: date, grace_days: int) -> str:
    """Owner decisions Q3 and Q4 (28 Nov). No vendor name, no amounts."""
    more = f"; it may take up to {grace_days} more day{'s' if grace_days != 1 else ''}" if grace_days else ""
    return f"Your order for {ticket.ticket_number} is expected by {day(when)}{more}. Thank you for your patience."


async def _stop_timers(session: AsyncSession, po: PurchaseOrder, now: datetime) -> int:
    stopped = await session.execute(update(Reminder).where(Reminder.po_id == po.id, Reminder.status == "due",
                                                           Reminder.kind.in_(PO_TIMERS))
                                    .values(status="cancelled", done_at=now))
    return stopped.rowcount or 0


async def _apply(session: AsyncSession, identity: IdentityClient, po: PurchaseOrder, ticket: Ticket, value: date,
                 *, source: str, by: str, now: datetime, reply: PoReply | None = None,
                 reason: str | None = None) -> str:
    """Store the vendor's date. Deliver by never changes: the penalty counts from it (owner, 28 Nov)."""
    outcome = "confirmed" if value <= po.deliver_by else "later"
    po.vendor_delivery_date, po.delivery_date_status = value, outcome
    po.date_confirmed_at, po.date_set_by = now, by
    if reply is not None:
        reply.status, reply.vendor_date, reply.date_source = outcome, value, source
    stopped = await _stop_timers(session, po, now)
    who = "the finance agent" if source == "agent" else "the vendor"
    if outcome == "confirmed":
        work = (f"Delivery date for {po.po_number} confirmed by {who}: {day(value)} (on or before Deliver by "
                f"{day(po.deliver_by)}).")
    else:
        work = (f"The delivery date {day(value)} given by {who} for {po.po_number} is LATER than the PO Deliver by "
                f"{day(po.deliver_by)}. The PO date stays; the late-delivery penalty counts from it.")
    if reason:
        work += f" Reason: {reason}"
    await T.add_note(session, ticket, "work", work, author_id=by, author_type="bot" if by == T.BOT else "person",
                     on_behalf_of=ticket.requester_id)
    if outcome == "later":
        agent = await RFQ._agent(identity, ticket)
        if agent:
            await MAIL.send(session, kind="po_date_later", to=[agent],
                            subject=f"{ticket.ticket_number}: vendor delivery date later than the PO", body=work,
                            ticket=ticket)
    await T.add_note(session, ticket, "customer", expected_note(ticket, value, po.grace_days),
                     author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    publish(session, f"p2p.po_date_{outcome}", ticket_number=ticket.ticket_number, po_number=po.po_number,
            vendor_date=value.isoformat(), deliver_by=po.deliver_by.isoformat(), source=source, by=by,
            cancelled_timers=stopped)
    log.info(f"po_date_{outcome}", extra={"ticket": ticket.ticket_number, "source": source})
    return outcome


# ---------------------------------------------------------------- worker
async def run_one(session: AsyncSession, reminder_id: int, po_id: uuid.UUID | None, kind: str, now: datetime,
                  settings: Settings, identity: IdentityClient | None = None,
                  reader: PoDateReader | None = None) -> int:
    reminder = await session.scalar(select(Reminder).where(Reminder.id == reminder_id)
                                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if reminder is None or reminder.status != "due":
        return 0
    identity = identity or IdentityClient()
    if kind == "po_reply_read":
        return await _read(session, identity, reminder, now, settings, reader)
    po = await _po(session, po_id, lock=True) if po_id else None
    ticket = await session.scalar(select(Ticket).where(Ticket.id == reminder.ticket_id).with_for_update()
                                  .execution_options(populate_existing=True))
    if po is None or po.delivery_date_status in DONE or ticket.status in T.CLOSED:
        reminder.status, reminder.done_at = "cancelled", now
        publish(session, "p2p.reminder_cancelled", reminder_id=reminder.id, kind=reminder.kind,
                ticket_number=ticket.ticket_number, reason="nothing to wait for")
        return 0
    vendor = await session.get(Vendor, po.vendor_id)
    agent = await RFQ._agent(identity, ticket)
    ref = reference(po, ticket)
    if kind == "po_vendor_reminder":
        await MAIL.send(session, kind="po_date_reminder", to=[], vendor=vendor, cc=[agent] if agent else [],
                        subject=f"Reminder: purchase order {ref}: please confirm the delivery date",
                        body="\n".join([f"Dear {vendor.contact_person or f'{vendor.name} team'},", "",
                                        f"We have not received the delivery date for our purchase order {po.po_number} "
                                        "yet. Please reply with the date you will deliver (a calendar date), keeping "
                                        f"the reference \"{ref}\" in the subject.",
                                        "We never accept bank details by email."]), ticket=ticket)
        publish(session, "p2p.po_reminder_sent", ticket_number=ticket.ticket_number, po_number=po.po_number,
                vendor_code=vendor.vendor_code)
        log.info("po_reminder_sent", extra={"ticket": ticket.ticket_number})
    else:   # po_agent_alert
        text = (f"No delivery date from {vendor.vendor_code} ({vendor.name}) for purchase order {po.po_number} "
                f"{settings.po_date_agent_hours} hours after it was sent. Please call the vendor, then set the date "
                "on the ticket (Purchase order > Set delivery date).")
        await T.add_note(session, ticket, "work", text, author_id=T.BOT, author_type="bot",
                         on_behalf_of=ticket.requester_id)
        if agent:
            await MAIL.send(session, kind="po_date_agent_alert", to=[agent],
                            subject=f"{ticket.ticket_number}: no delivery date from the vendor", body=text,
                            ticket=ticket)
        publish(session, "p2p.po_agent_alerted", ticket_number=ticket.ticket_number, po_number=po.po_number,
                agent_emailed=agent is not None)
        log.info("po_agent_alerted", extra={"ticket": ticket.ticket_number})
    reminder.status, reminder.done_at = "done", now
    await session.flush()
    return 1


async def _read(session: AsyncSession, identity: IdentityClient, reminder: Reminder, now: datetime,
                settings: Settings, reader: PoDateReader | None) -> int:
    email = await session.get(EmailMessage, reminder.email_id) if reminder.email_id else None
    reply = await session.scalar(select(PoReply).where(PoReply.email_id == email.id)) if email else None
    if reply is None or reply.status != "reading":
        reminder.status, reminder.done_at = "cancelled", now
        return 0
    po = await _po(session, reply.po_id)
    ticket = await session.get(Ticket, email.ticket_id)
    flags = dict(reply.flags or {})
    if ticket.status in T.CLOSED:
        result = DateResult(outcome="skipped")
    else:
        attachments = (await session.scalars(select(EmailAttachment).where(EmailAttachment.email_id == email.id)
                                             .order_by(EmailAttachment.created_at))).all()
        reader = reader or PoDateReader(ChatClient(), settings)
        # the model call runs while only this reminder row is locked (as for quotes)
        result = await reader.read(email_text=email.body or "",
                                   pdf_text="\n".join(a.extracted_text or "" for a in attachments),
                                   po_number=po.po_number, po_date=po.po_date, deliver_by=po.deliver_by, flags=flags)
        flags = result.flags or flags
    reply.read_attempts += 1
    if result.outcome == "unavailable":
        if reply.read_attempts < settings.quote_read_max_attempts:
            reminder.due_at = now + timedelta(minutes=settings.quote_read_retry_minutes)   # stays due
            publish(session, "p2p.po_date_read_failed", ticket_number=ticket.ticket_number, attempt=reply.read_attempts,
                    will_retry=True)
            await session.flush()
            return 1
        flags["read_failed"] = True

    po = await _po(session, po.id, lock=True)
    ticket = await session.scalar(select(Ticket).where(Ticket.id == ticket.id).with_for_update()
                                  .execution_options(populate_existing=True))
    vendor = await session.get(Vendor, po.vendor_id)
    if result.outcome == "blocked":
        flags["instruction_text_found" if result.reason == "PROMPT_INJECTION" else "blocked_text"] = True
    elif result.outcome == "no_text":
        flags["no_text"] = True
    elif result.outcome == "unparsed":
        flags["unreadable_answer"] = True
    reply.flags, reply.model, reply.read_at = flags, result.model, now
    review = any(flags.get(f) for f in REVIEW_FLAGS) or result.outcome == "skipped"
    bank = bool(flags.get("bank_details_sent"))

    if result.outcome in DONE and not review:
        status = await _apply(session, identity, po, ticket, result.value, source="model", by=T.BOT, now=now,
                              reply=reply)
        if bank:
            await _ask_vendor(session, identity, po, ticket, vendor, reply, ask_date=False, bank=True, now=now)
    elif review:
        reply.status, status = "needs_review", "needs_review"
        if po.delivery_date_status not in DONE:
            po.delivery_date_status = "needs_review"
        why = "; ".join(FLAG_TEXT.get(f, f) for f in QUOTES.flag_list(flags) if f in FLAG_TEXT)
        await T.add_note(session, ticket, "work",
                         f"Vendor reply to {po.po_number} needs review: {why or 'it could not be read'}. Please read it "
                         "and set the delivery date on the ticket (Purchase order > Set delivery date).",
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    else:   # no date, or a date that is not written in the reply (owner: unclear -> ask the vendor once)
        reply.status, reply.reason, status = "no_date", result.reason, "no_date"
        await T.add_note(session, ticket, "work",
                         f"Vendor reply to {po.po_number} has no clear delivery date ({result.reason}).",
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
        await _ask_vendor(session, identity, po, ticket, vendor, reply, ask_date=True, bank=bank, now=now)
    publish(session, "p2p.po_date_read", ticket_number=ticket.ticket_number, po_number=po.po_number,
            vendor_code=vendor.vendor_code, status=status, outcome=result.outcome,
            vendor_date=result.value.isoformat() if result.value else None, reason=result.reason,
            flags=QUOTES.flag_list(flags), model=result.model)
    log.info("po_date_read", extra={"ticket": ticket.ticket_number, "status": status})
    reminder.status, reminder.done_at = "done", now
    await session.flush()
    return 1


async def _ask_vendor(session: AsyncSession, identity: IdentityClient, po: PurchaseOrder, ticket: Ticket,
                      vendor: Vendor, reply: PoReply, *, ask_date: bool, bank: bool, now: datetime) -> None:
    """At most ONE email per reply (agent in CC): the date request and/or the bank-details note."""
    if reply.vendor_asked_at is not None or not (ask_date or bank):
        return
    try:
        agent = await RFQ._agent(identity, ticket)
    except IdentityUnavailable:
        agent = None
    ref = reference(po, ticket)
    lines = [f"Dear {vendor.contact_person or f'{vendor.name} team'},", "",
             f"Thank you for your reply to our purchase order {po.po_number}."]
    if ask_date:
        lines += ["", "Please tell us the calendar date on which you will deliver (for example 05 Dec 2026)."]
    if bank:
        lines += ["", "Your reply contained bank details. We do not accept bank details by email."]
    lines += ["", f"Please reply to this email and keep the reference \"{ref}\" in the subject."]
    subject = (f"Purchase order {ref}: please confirm the delivery date" if ask_date
               else f"Purchase order {ref}: bank details are not accepted by email")
    await MAIL.send(session, kind="po_date_request", to=[], vendor=vendor, cc=[agent] if agent else [],
                    subject=subject, body="\n".join(lines), ticket=ticket)
    reply.vendor_asked_at = now
    po_asked = "date" if ask_date else "bank_note"
    publish(session, "p2p.po_date_requested", ticket_number=ticket.ticket_number, po_number=po.po_number,
            vendor_code=vendor.vendor_code, asked=po_asked, bank_details_note=bank)
    log.info("po_date_requested", extra={"ticket": ticket.ticket_number, "asked": po_asked})


# ---------------------------------------------------------------- the agent sets the date (Q5)
async def set_date(session: AsyncSession, identity: IdentityClient, agent_id: uuid.UUID, number: str, value: date,
                   reason: str, *, now: datetime | None = None) -> dict:
    from app.supervisor import finalise as FIN
    from app.supervisor import purchase_order as PO
    now = now or _now()
    reason = " ".join((reason or "").split())
    if not reason:
        raise PurchaseError(422, "reason_required", "Give a reason (for example: confirmed by phone).")
    if len(reason) > MAX_REASON:
        raise PurchaseError(422, "reason_too_long", f"At most {MAX_REASON} characters.")
    ticket = await V.get_ticket(session, number)
    po = await PO.get_po(session, ticket)
    if po is None:
        raise PurchaseError(404, "po_not_found", f"{ticket.ticket_number} has no purchase order yet.")
    po = await _po(session, po.id, lock=True)
    ticket = await V.get_ticket(session, number, lock=True)
    FIN._assigned_only(ticket, agent_id)
    if ticket.status in T.CLOSED:
        raise PurchaseError(409, "ticket_closed", f"Ticket {ticket.ticket_number} is {ticket.status}.")
    if value < po.po_date:
        raise PurchaseError(422, "date_before_po", f"The date must be on or after the PO date {day(po.po_date)}.")
    if po.vendor_delivery_date == value and po.delivery_date_status in DONE:
        return {"action": "unchanged", "ticket_number": ticket.ticket_number, "delivery_date_status":
                po.delivery_date_status}
    outcome = await _apply(session, identity, po, ticket, value, source="agent", by=str(agent_id), now=now,
                           reason=reason)
    publish(session, "p2p.po_date_set_by_agent", ticket_number=ticket.ticket_number, po_number=po.po_number,
            vendor_date=value.isoformat(), outcome=outcome, reason=F.mask_text(reason), by=str(agent_id))
    await session.flush()
    return {"action": outcome, "ticket_number": ticket.ticket_number, "delivery_date_status": outcome,
            "vendor_delivery_date": value.isoformat()}
