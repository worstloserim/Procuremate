"""Supervisor, stage 6 second part: vendor replies to the RFQ (docs/P2P_DESIGN.md sections 4, 9, 10, 12, 13;
Batch P2.2, owner decisions 27 Nov). Plain rules; the one AI step is app/agents/quote_reader.py.

  receive_reply()   Mail tool, inbound (simulator only for now). The reply is matched by its reference
                    "RTxxxxxxx / Vxxxx": unknown, closed, or a vendor we never asked -> refused (audited). The From
                    address must be the vendor's (A5). PDF: size and type checks, text only (B2: stored in the
                    object store with its sha256; A2: not stored at all when it carries bank details). Bank details
                    are masked in the stored text and flagged. One quote row per reply ("reading"); a later reply
                    supersedes the earlier one. One quote_read job for the P2P worker (B6).
  run_one()         P2P worker / the API's one background try (B6). The reminder row is locked FOR UPDATE SKIP
                    LOCKED and marked done in the same transaction as the result, so a reply is read once.
                    Status: complete | incomplete | declined | needs_review. Missing fields -> one email to the
                    vendor (agent in CC) asking only for those. The first quote -> one customer note.
  correct_field()   the agent corrects a value with a reason (source = agent, audited).
  mark_complete()   the agent marks a quote complete.

Lock order: reminder (quote_read) -> rfq -> rfq_vendor -> quote -> ticket (rfq.py: rfq -> reminder -> ticket; the
reminder rows differ, so the two never wait on each other in a circle).
Audit events and logs hold vendor codes, ids, counts and hashes: never an email address, PAN, GSTIN or bank data.
"""
import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from ff_observability.request_id import set_request_id
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.quote_reader import QuoteReader, ReadResult
from app.clients.chat import ChatClient
from app.core.wiring import get_store
from app.events.publisher import publish
from app.mail import inbound as IN
from app.masterdata import fields as F
from app.masterdata import settings_data as C
from app.models import (EmailAttachment, EmailMessage, Item, Quote, QuoteField, Reminder, Requisition,
                        RequisitionLine, Rfq, RfqVendor, Ticket, Vendor)
from app.settings import Settings, get_settings
from app.supervisor import rfq as RFQ
from app.tools import check as CHECK
from app.tools import mail as MAIL
from app.tools import ticket as T
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.quotes")

KINDS = ("quote_read",)
VENDOR_REPLY = "vendor_reply"
MAX_REASON = 500
# Flags that need a person: the quote goes to needs_review even when every field passed.
REVIEW_FLAGS = ("bank_details_sent", "instruction_text_found", "blocked_text", "text_cut", "no_text",
                "pdf_encrypted", "pdf_too_many_pages", "pdf_unreadable", "pdf_no_text", "read_failed",
                "unreadable_answer", "rfq_closed")
# With these the model did not see (all of) the quote, so the vendor is NOT asked for "missing" fields (A3).
NO_ASK_FLAGS = tuple(f for f in REVIEW_FLAGS if f != "bank_details_sent")
FLAG_TEXT = {
    "bank_details_sent": "the vendor sent bank details: they were removed and the PDF was not stored; bank details "
                         "are never accepted by email, so ask the vendor for a clean copy",
    "instruction_text_found": "the reply contains text that looks like instructions to the bot; the model did not "
                              "read it, so please read the quote yourself and fill the fields",
    "blocked_text": "the reply has text the input guard does not allow; please read it yourself",
    "text_cut": "the reply was too long, so only the first part was read",
    "no_text": "the reply has no text to read",
    "pdf_encrypted": "the PDF is password protected, so it could not be read",
    "pdf_too_many_pages": "the PDF has too many pages to read",
    "pdf_unreadable": "the PDF could not be read",
    "pdf_no_text": "the PDF has no text (a scan?); no OCR in this version, please read it yourself",
    "read_failed": "the model could not be reached after several tries; please fill the fields yourself",
    "unreadable_answer": "the model's answer could not be read twice; please fill the fields yourself",
    "rfq_closed": "the RFQ or ticket was closed before the reply was read",
}
STATUS_TEXT = {"complete": "complete", "incomplete": "incomplete", "declined": "declined",
               "needs_review": "needs review"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _vendor_text(vendor: Vendor) -> str:
    return f"{vendor.vendor_code} ({vendor.name})"


def flag_list(flags: dict | None) -> list[str]:
    return sorted(k for k, v in (flags or {}).items() if v)


# ---------------------------------------------------------------- receive (Mail tool, inbound)
def _refuse(session: AsyncSession, status: int, code: str, message: str, *, by: uuid.UUID,
            ticket_number: str | None = None, vendor_code: str | None = None) -> PurchaseError:
    """A refused reply is audited (keep=True commits only this event)."""
    publish(session, "p2p.vendor_reply_refused", reason=code, ticket_number=ticket_number, vendor_code=vendor_code,
            by=str(by))
    log.info("vendor_reply_refused", extra={"reason": code})
    return PurchaseError(status, code, message, keep=True)


async def receive_reply(session: AsyncSession, *, user_id: uuid.UUID, reference: str, from_address: str,
                        text: str | None, pdf: tuple[str, str, bytes] | None, request_id: str,
                        now: datetime | None = None, settings: Settings | None = None) -> dict:
    """pdf = (file name, content type, bytes) or None. The same request id again returns the saved reply
    (rule 12). Returns {created, message_id, ticket_number, vendor_code, quote_id, flags, attachment}."""
    settings, now = settings or get_settings(), now or _now()
    message_id = f"sim-in-{request_id}"
    existing = await session.scalar(select(EmailMessage).where(EmailMessage.message_id == message_id))
    if existing is not None:
        return {**await _reply_view(session, existing), "created": False}

    ref = IN.find_reference(reference)
    if ref is None:
        raise _refuse(session, 422, "reference_not_found",
                      "Give the RFQ reference as it is in the RFQ subject, for example RT0000012 / V0003.", by=user_id)
    number, code = ref
    ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == number))
    rfq = await RFQ.latest_rfq(session, ticket, lock=True) if ticket is not None else None
    if rfq is None:
        raise _refuse(session, 404, "unknown_reference", f"There is no RFQ {number} / {code}.", by=user_id,
                      ticket_number=number, vendor_code=code)
    vendor = await session.scalar(select(Vendor).where(Vendor.vendor_code == code))
    row = None
    if vendor is not None:
        row = await session.scalar(select(RfqVendor).where(RfqVendor.rfq_id == rfq.id, RfqVendor.vendor_id == vendor.id)
                                   .with_for_update().execution_options(populate_existing=True))
    if row is None or row.status == "not_sent":
        raise _refuse(session, 404, "unknown_reference", f"Vendor {code} was not asked for a quote on {number}.",
                      by=user_id, ticket_number=number, vendor_code=code)
    if rfq.status != "open" or ticket.status in T.CLOSED:
        raise _refuse(session, 409, "closed_reference",
                      f"The RFQ {number} / {code} is closed; replies are no longer accepted.", by=user_id,
                      ticket_number=number, vendor_code=code)
    if not IN.sender_ok(from_address, vendor.quote_email, settings.public_domains()):
        raise _refuse(session, 422, "sender_not_registered",
                      f"The sender is not the registered quote email of {code} (Data admin > Vendors).", by=user_id,
                      ticket_number=number, vendor_code=code)
    body = IN.clean_text(text)
    if not body and pdf is None:
        raise PurchaseError(422, "empty_reply", "Paste the email text or attach the PDF.")

    pdf_result, raw = None, None
    if pdf is not None:
        file_name, content_type, raw = pdf
        try:
            IN.check_pdf(raw, file_name=file_name, max_mb=settings.quote_pdf_max_mb)
        except IN.PdfRefused as refused:
            raise _refuse(session, 413 if refused.code == "file_too_large" else 422, refused.code, str(refused),
                          by=user_id, ticket_number=number, vendor_code=code) from None
        pdf_result = await asyncio.to_thread(IN.read_pdf, raw, max_pages=settings.quote_pdf_max_pages)

    body, bank_in_body = IN.mask_bank_details(body)
    pdf_text, bank_in_pdf = IN.mask_bank_details(pdf_result.text) if pdf_result else ("", False)
    flags = {}
    if bank_in_body or bank_in_pdf:
        flags["bank_details_sent"] = True
    if pdf_result and pdf_result.problem:
        flags[f"pdf_{pdf_result.problem}"] = True

    earlier = await session.scalar(select(Quote).where(Quote.rfq_vendor_id == row.id, Quote.is_current.is_(True))
                                   .with_for_update().execution_options(populate_existing=True))
    ticket = await session.scalar(select(Ticket).where(Ticket.id == ticket.id)
                                  .with_for_update().execution_options(populate_existing=True))
    mailbox = await C.get_value(session, C.MAILBOX)
    email = EmailMessage(message_id=message_id, direction="in", mail_mode="simulator", kind=VENDOR_REPLY,
                         ticket_id=ticket.id, from_address=from_address.strip(),
                         to_addresses=[a for a in [(mailbox or {}).get("address")] if a],
                         subject=f"Re: RFQ {number} / {code}", body=body, status="received", vendor_id=vendor.id,
                         rfq_vendor_id=row.id, in_reply_to=row.message_id, received_by=user_id, flags=flags,
                         sent_at=now)
    session.add(email)
    await session.flush()

    attachment = None
    if pdf_result is not None:
        keep_file = not bank_in_pdf                      # A2: a PDF with bank details is not stored
        key = f"vendor-replies/{number}/{email.id}.pdf" if keep_file else None
        if keep_file:
            await get_store().put(key, raw)
        attachment = EmailAttachment(email_id=email.id, file_name=IN.clean_text(file_name)[:200] or "quote.pdf",
                                     content_type="application/pdf", size_bytes=pdf_result.size,
                                     sha256=pdf_result.sha256, pages=pdf_result.pages, extracted_text=pdf_text or None,
                                     problem=pdf_result.problem, stored=keep_file, storage_key=key)
        session.add(attachment)

    quote_id = uuid.uuid4()
    if earlier is not None:                              # a later reply supersedes the earlier one (kept)
        earlier.is_current, earlier.superseded_at, earlier.updated_at = False, now, now
        await session.flush()
    session.add(Quote(id=quote_id, rfq_vendor_id=row.id, email_id=email.id, status="reading", flags=flags))
    await session.flush()
    if earlier is not None:
        earlier.superseded_by = quote_id
        publish(session, "p2p.quote_superseded", ticket_number=number, vendor_code=code, quote_id=str(earlier.id),
                superseded_by=str(quote_id))
    row.status, row.replied_at = "replied", now
    session.add(Reminder(kind="quote_read", ticket_id=ticket.id, email_id=email.id, seq=1, due_at=now))
    publish(session, "p2p.vendor_reply_received", message_id=message_id, mail_mode="simulator",
            ticket_number=number, vendor_code=code, rfq_id=str(rfq.id), quote_id=str(quote_id),
            has_text=bool(body), attachment_sha256=[pdf_result.sha256] if pdf_result else [],
            pdf_stored=bool(attachment and attachment.stored), flags=flag_list(flags), received_by=str(user_id))
    log.info("vendor_reply_received", extra={"ticket": number, "has_pdf": pdf_result is not None,
                                             "flags": flag_list(flags)})
    await session.flush()
    return {**await _reply_view(session, email), "created": True}


async def _reply_view(session: AsyncSession, email: EmailMessage) -> dict:
    quote = await session.scalar(select(Quote).where(Quote.email_id == email.id))
    row = await session.get(RfqVendor, email.rfq_vendor_id)
    vendor = await session.get(Vendor, row.vendor_id)
    ticket = await session.get(Ticket, email.ticket_id)
    attachments = (await session.scalars(select(EmailAttachment).where(EmailAttachment.email_id == email.id))).all()
    return {"message_id": email.message_id, "email_id": str(email.id), "ticket_number": ticket.ticket_number,
            "vendor_code": vendor.vendor_code, "quote_id": str(quote.id) if quote else None,
            "quote_status": quote.status if quote else None, "flags": flag_list(email.flags),
            "attachments": [attachment_view(a) for a in attachments]}


def attachment_view(a: EmailAttachment) -> dict:
    return {"id": str(a.id), "file_name": a.file_name, "size_bytes": a.size_bytes, "pages": a.pages,
            "sha256": a.sha256, "stored": a.stored, "problem": a.problem}


# ---------------------------------------------------------------- read (P2P worker, B6)
def _status(checks: dict, flags: dict) -> str:
    if any(c.check == CHECK.REVIEW for c in checks.values()) or any(flags.get(f) for f in REVIEW_FLAGS):
        return "needs_review"
    if CHECK.missing_fields(checks):
        return "incomplete"
    return "complete"


async def _write_fields(session: AsyncSession, quote: Quote, checks: dict, now: datetime) -> None:
    for name in CHECK.QUOTE_FIELDS:
        c = checks[name]
        session.add(QuoteField(quote_id=quote.id, field=name, value=c.value, source=c.source, check_status=c.check,
                               reason=c.reason, set_by=T.BOT, set_at=now))


async def _context(session: AsyncSession, email: EmailMessage):
    row = await session.get(RfqVendor, email.rfq_vendor_id)
    rfq = await session.get(Rfq, row.rfq_id)
    req = await session.get(Requisition, rfq.requisition_id)
    line = await session.scalar(select(RequisitionLine).where(RequisitionLine.requisition_id == req.id,
                                                              RequisitionLine.line_no == 1))
    item = await RFQ.ordered_item(session, line)      # P2.5: also an item that is not in the catalogue
    return row, rfq, req, line, item


async def run_one(session: AsyncSession, reminder_id: int, email_id: uuid.UUID | None, now: datetime,
                  settings: Settings, reader: QuoteReader | None = None, identity=None) -> int:
    reminder = await session.scalar(select(Reminder).where(Reminder.id == reminder_id)
                                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if reminder is None or reminder.status != "due":
        return 0                                       # another reader has it (B6), or it is done
    email = await session.get(EmailMessage, email_id) if email_id else None
    quote = await session.scalar(select(Quote).where(Quote.email_id == email.id)) if email else None
    if quote is None or quote.status != "reading":
        reminder.status, reminder.done_at = "cancelled", now
        return 0
    row, rfq, req, line, item = await _context(session, email)
    ticket = await session.get(Ticket, email.ticket_id)
    flags = dict(quote.flags or {})
    if rfq.status != "open" or ticket.status in T.CLOSED:
        flags["rfq_closed"] = True
        result = ReadResult(outcome="skipped")
    else:
        attachments = (await session.scalars(select(EmailAttachment).where(EmailAttachment.email_id == email.id)
                                             .order_by(EmailAttachment.created_at))).all()
        reader = reader or QuoteReader(ChatClient(), settings)
        # The model call runs while only this reminder row is locked (owner decision B6).
        result = await reader.read(email_text=email.body or "",
                                   pdf_text="\n".join(a.extracted_text or "" for a in attachments),
                                   item=RFQ.label(item), quantity=line.quantity, unit=item.unit,
                                   flags=flags)
        flags = result.flags or flags
    quote.read_attempts += 1

    if result.outcome == "unavailable":
        if quote.read_attempts < settings.quote_read_max_attempts:
            reminder.due_at = now + timedelta(minutes=settings.quote_read_retry_minutes)   # stays due
            publish(session, "p2p.quote_read_failed", ticket_number=ticket.ticket_number, quote_id=str(quote.id),
                    attempt=quote.read_attempts, will_retry=True)
            log.info("quote_read_retry", extra={"ticket": ticket.ticket_number, "attempt": quote.read_attempts})
            await session.flush()
            return 1
        flags["read_failed"] = True
        publish(session, "p2p.quote_read_failed", ticket_number=ticket.ticket_number, quote_id=str(quote.id),
                attempt=quote.read_attempts, will_retry=False)

    # the result is saved: lock in the usual order
    rfq = await session.scalar(select(Rfq).where(Rfq.id == rfq.id).with_for_update()
                               .execution_options(populate_existing=True))
    row = await session.scalar(select(RfqVendor).where(RfqVendor.id == row.id).with_for_update()
                               .execution_options(populate_existing=True))
    quote = await session.scalar(select(Quote).where(Quote.id == quote.id).with_for_update()
                                 .execution_options(populate_existing=True))
    ticket = await session.scalar(select(Ticket).where(Ticket.id == ticket.id).with_for_update()
                                  .execution_options(populate_existing=True))
    vendor = await session.get(Vendor, row.vendor_id)

    if result.outcome == "blocked":
        flags["instruction_text_found" if result.reason == "PROMPT_INJECTION" else "blocked_text"] = True
    elif result.outcome == "no_text":
        flags["no_text"] = True
    elif result.outcome == "unparsed":
        flags["unreadable_answer"] = True

    if result.outcome == "declined":
        status, checks = "declined", {}
    else:
        checks = result.checks if result.outcome == "read" else _empty_checks(settings)
        status = _status(checks, flags)
        await _write_fields(session, quote, checks, now)
    quote.status, quote.flags, quote.model, quote.read_at, quote.updated_at = status, flags, result.model, now, now
    if quote.is_current:
        row.status = "declined" if status == "declined" else "replied"

    missing = CHECK.missing_fields(checks) if checks else []
    confirm = CHECK.unconfirmed_fields(checks) if checks else []
    bank = bool(flags.get("bank_details_sent"))
    asked = False
    # At most ONE email per reply: missing fields, values to confirm and the bank-details request together.
    if ((missing or confirm or bank) and quote.is_current and result.outcome == "read"
            and quote.missing_asked_at is None and not any(flags.get(f) for f in NO_ASK_FLAGS)):
        await _ask_vendor(session, ticket, vendor, line, item, missing, confirm, checks, bank, identity)
        quote.missing_asked_at, asked = now, True
        publish(session, "p2p.quote_fields_requested", ticket_number=ticket.ticket_number,
                vendor_code=vendor.vendor_code, quote_id=str(quote.id), fields=missing, confirm=confirm,
                bank_details_note=bank)
        log.info("quote_fields_requested", extra={"ticket": ticket.ticket_number, "fields": len(missing),
                                                  "confirm": len(confirm), "bank_details_note": bank})

    if (quote.is_current and status != "declined" and rfq.first_quote_noted_at is None
            and not flags.get("rfq_closed")):
        rfq.first_quote_noted_at = now
        await T.add_note(session, ticket, "customer",
                         f"Quotes from vendors are coming in for your request {ticket.ticket_number}. Finance support "
                         "will compare them and keep you updated.",
                         author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    await T.add_note(session, ticket, "work", _work_note(vendor, status, checks, flags, missing, confirm, asked, quote),
                     author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)

    total = checks.get("total").value if checks.get("total") else None
    publish(session, "p2p.quote_read", ticket_number=ticket.ticket_number, vendor_code=vendor.vendor_code,
            rfq_id=str(rfq.id), quote_id=str(quote.id), status=status, outcome=result.outcome, total=total,
            confidence={k: c.check for k, c in checks.items()}, sources={k: c.source for k, c in checks.items()},
            missing=missing, flags=flag_list(flags), model=result.model, is_current=quote.is_current)
    if status == "declined":
        publish(session, "p2p.quote_declined", ticket_number=ticket.ticket_number, vendor_code=vendor.vendor_code,
                quote_id=str(quote.id))
    log.info("quote_read", extra={"ticket": ticket.ticket_number, "status": status, "outcome": result.outcome})
    if quote.is_current and not flags.get("rfq_closed"):     # P2.3 (Q2): every asked vendor answered?
        from app.supervisor import finalise as FIN
        await FIN.maybe_recommend_early(session, identity, rfq, ticket, now, settings)
    reminder.status, reminder.done_at = "done", now
    await session.flush()
    return 1


def _empty_checks(settings: Settings) -> dict:
    """Nothing was read by the model: every field missing, validity and currency by default; the agent fills them."""
    return CHECK.check_quote({}, quantity=Decimal("1"), source_text="", gst_rates=settings.gst_rates(),
                             tolerance_pct=settings.quote_total_tolerance_pct,
                             tolerance_inr=settings.quote_total_tolerance_inr,
                             validity_default_days=settings.quote_validity_default_days)


def _work_note(vendor: Vendor, status: str, checks: dict, flags: dict, missing: list[str], confirm: list[str],
               asked: bool, quote: Quote) -> str:
    parts = [f"Quote from {_vendor_text(vendor)} read: {STATUS_TEXT[status]}."]
    if status == "declined":
        parts.append("The vendor cannot supply or will not quote.")
    total = checks.get("total")
    if total and total.value:
        parts.append(f"Total {CHECK.inr(Decimal(total.value))} including GST.")
    review = [CHECK.FIELD_LABELS[k] for k, c in checks.items() if c.check == CHECK.REVIEW]
    if review:
        parts.append("Please check: " + ", ".join(review) + ".")
    if missing:
        parts.append("Missing: " + ", ".join(CHECK.FIELD_LABELS[f] for f in missing) + ".")
    if confirm:
        parts.append("Not written by the vendor: " + ", ".join(CHECK.FIELD_LABELS[f] for f in confirm) + ".")
    if asked:
        asks = (["send the missing details"] if missing else []) + (["confirm the values above"] if confirm else []) \
            + (["send the quotation again without bank details"] if flags.get("bank_details_sent") else [])
        parts.append("One email asked the vendor to " + " and ".join(asks) + " (finance agent in CC).")
    for flag in flag_list(flags):
        if flag in FLAG_TEXT:
            parts.append(FLAG_TEXT[flag][0].upper() + FLAG_TEXT[flag][1:] + ".")
    if not quote.is_current:
        parts.append("A later reply from this vendor replaces this one.")
    return " ".join(parts)


BANK_REQUEST = ("Your reply contained bank details. We do not accept bank details by email; please send your "
                "quotation again without them.")


def _shown(field: str, value: str) -> str:
    return CHECK.inr(Decimal(value)) if field in ("unit_price", "total") else (
        f"{value}%" if field == "gst_percent" else f"{value} days")


def vendor_request(*, ref: str, what: str, greeting: str, missing: list[str], confirm: list[str], checks: dict,
                   bank: bool) -> tuple[str, str]:
    """Subject and body of the ONE email per reply (section 4 stage 6; owner fixes after the P2.2 manual test):
    missing fields, values the vendor never wrote ("please confirm"), and the bank-details request."""
    lines = [f"Dear {greeting},", "", f"Thank you for your quotation for RFQ {ref} ({what})."]
    if missing:
        lines += ["", "Please send us these missing details:", *[f"- {CHECK.FIELD_LABELS[f]}" for f in missing]]
    if confirm:
        lines += ["", "Please confirm these values; we could not find them written in your reply:",
                  *[f"- {CHECK.FIELD_LABELS[f]}: {_shown(f, checks[f].value)}?" for f in confirm]]
    if bank:
        lines += ["", BANK_REQUEST]
    lines += ["", f"Please reply to this email and keep the RFQ reference {ref} in the subject."]
    if not bank:
        lines.append("Please do not send bank details by email.")
    if missing or confirm:
        subject = f"RFQ {ref}: please send the missing details" if missing else f"RFQ {ref}: please confirm your quote"
    else:
        subject = f"RFQ {ref}: please send your quotation again without bank details"
    return subject, "\n".join(lines)


async def _ask_vendor(session: AsyncSession, ticket: Ticket, vendor: Vendor, line: RequisitionLine, item: Item,
                      missing: list[str], confirm: list[str], checks: dict, bank: bool, identity) -> None:
    """Once per reply, agent in CC."""
    from app.clients.identity import IdentityClient, IdentityUnavailable
    try:
        agent = await RFQ._agent(identity or IdentityClient(), ticket)
    except IdentityUnavailable:
        agent = None                                    # the email still goes; nobody in CC this time
        log.warning("quote_missing_agent_unknown")
    subject, body = vendor_request(ref=f"{ticket.ticket_number} / {vendor.vendor_code}", what=RFQ._what(line, item),
                                   greeting=vendor.contact_person or f"{vendor.name} team", missing=missing,
                                   confirm=confirm, checks=checks, bank=bank)
    await MAIL.send(session, kind="quote_missing_fields", to=[], vendor=vendor, cc=[agent] if agent else [],
                    subject=subject, body=body, ticket=ticket)


async def read_now(email_id: uuid.UUID, request_id: str | None) -> None:
    """The API's one try right after the reply is saved (B6). The worker picks up anything left. Never raises."""
    from app.db import SessionLocal
    if request_id:
        set_request_id(request_id)
    try:
        async with SessionLocal() as session:
            reminder_id = await session.scalar(select(Reminder.id).where(
                Reminder.email_id == email_id, Reminder.kind == "quote_read", Reminder.status == "due"))
            if reminder_id is not None:
                await run_one(session, reminder_id, email_id, _now(), get_settings())
                await session.commit()
    except Exception:
        log.exception("quote_read_now_failed")


# ---------------------------------------------------------------- agent review (section 4 stage 6)
def _value(field: str, raw: str) -> str:
    """The agent's value as stored text; ValueError with a plain message when it is wrong."""
    text = str(raw or "").strip()
    if field in ("unit_price", "total"):
        value = F.money(text.replace("₹", ""))
        if value <= 0:
            raise ValueError("must be more than 0")
        return CHECK.plain(value.normalize())      # '184080', the same form as the model's values
    if field == "gst_percent":
        try:
            value = Decimal(text.rstrip("%").strip())
        except InvalidOperation:
            raise ValueError("must be a number such as 18") from None
        if not 0 <= value <= 100:
            raise ValueError("must be between 0 and 100")
        return CHECK.plain(value.normalize())
    if field in ("delivery_days", "validity_days"):
        number = F.whole(365)(text)
        if field == "validity_days" and number < 1:
            raise ValueError("must be at least 1 day")
        return str(number)
    if field == "payment_terms":
        if not text or len(text) > 200:
            raise ValueError("1 to 200 characters")
        return text
    if field == "currency":
        if len(text) != 3 or not text.isalpha():
            raise ValueError("a 3-letter code such as INR")
        return text.upper()
    raise ValueError("unknown field")


async def _agent_quote(session: AsyncSession, ticket: Ticket, quote_id: uuid.UUID) -> tuple[Quote, RfqVendor, Vendor]:
    """The quote, locked, if it belongs to this ticket's RFQ (lock order rfq -> rfq_vendor -> quote -> ticket:
    P2.3 locks the rfq first, because completing a quote may start the recommendation)."""
    found = (await session.execute(select(Quote, RfqVendor, Rfq).join(RfqVendor, RfqVendor.id == Quote.rfq_vendor_id)
                                   .join(Rfq, Rfq.id == RfqVendor.rfq_id)
                                   .where(Quote.id == quote_id, Rfq.ticket_id == ticket.id))).first()
    if found is None:
        raise PurchaseError(404, "quote_not_found", "This quote does not belong to the ticket.")
    await session.scalar(select(Rfq).where(Rfq.id == found[2].id).with_for_update()
                         .execution_options(populate_existing=True))
    quote = await session.scalar(select(Quote).where(Quote.id == quote_id).with_for_update()
                                 .execution_options(populate_existing=True))
    row = found[1]
    if not quote.is_current:
        raise PurchaseError(409, "quote_superseded", "A later reply from this vendor replaced this quote.")
    if quote.status in ("reading", "declined"):
        raise PurchaseError(409, "quote_not_editable", f"A quote that is {quote.status} cannot be changed.")
    return quote, row, await session.get(Vendor, row.vendor_id)


async def _fields(session: AsyncSession, quote: Quote) -> dict[str, QuoteField]:
    rows = (await session.scalars(select(QuoteField).where(QuoteField.quote_id == quote.id))).all()
    return {r.field: r for r in rows}


async def correct_field(session: AsyncSession, user_id: uuid.UUID, ticket: Ticket, quote_id: uuid.UUID, field: str,
                        raw_value: str, reason: str, identity=None) -> dict:
    if field not in CHECK.QUOTE_FIELDS:
        raise PurchaseError(422, "unknown_field", f"{field} is not a quote field.")
    reason = (reason or "").strip()
    if not reason or len(reason) > MAX_REASON:
        raise PurchaseError(422, "reason_required", f"Give a reason (at most {MAX_REASON} characters).")
    try:
        value = _value(field, raw_value)
    except ValueError as error:
        raise PurchaseError(422, "invalid_value", f"{CHECK.FIELD_LABELS[field]}: {error}.") from None
    quote, _, vendor = await _agent_quote(session, ticket, quote_id)
    now = _now()
    fields = await _fields(session, quote)
    old = fields.get(field)
    old_value, old_source = (old.value, old.source) if old else (None, None)
    if old is None:
        old = QuoteField(quote_id=quote.id, field=field)
        session.add(old)
    old.value, old.source, old.check_status = value, "agent", CHECK.OK
    old.reason, old.set_by, old.set_at = F.mask_text(reason), str(user_id), now
    fields[field] = old
    if quote.status != "complete":
        quote.status = _status_from_rows(fields, quote.flags)
    quote.updated_at = now
    await T.add_note(session, ticket, "work",
                     f"{CHECK.FIELD_LABELS[field]} on the quote from {_vendor_text(vendor)} set to {value} "
                     f"(was {old_value or 'empty'}). Reason: {reason}",
                     author_id=str(user_id), author_type="person")
    publish(session, "p2p.quote_field_corrected", ticket_number=ticket.ticket_number, vendor_code=vendor.vendor_code,
            quote_id=str(quote.id), field=field,
            old_value=F.mask_text(old_value) if field == "payment_terms" else old_value,
            new_value=F.mask_text(value) if field == "payment_terms" else value, old_source=old_source,
            reason=F.mask_text(reason), by=str(user_id), quote_status=quote.status)
    log.info("quote_field_corrected", extra={"ticket": ticket.ticket_number, "field": field})
    if quote.status == "complete":
        await _after_complete(session, ticket, quote, now, identity)
    await session.flush()
    return {"quote_id": str(quote.id), "status": quote.status, "field": field, "value": value}


def _status_from_rows(fields: dict[str, QuoteField], flags: dict) -> str:
    """After an agent change: flags still need a person (Mark complete), else from the field checks."""
    if any(f.check_status == CHECK.REVIEW for f in fields.values()) or any((flags or {}).get(f) for f in REVIEW_FLAGS):
        return "needs_review"
    if any(fields.get(f) is None or fields[f].check_status == CHECK.MISSING for f in CHECK.REQUIRED_FIELDS):
        return "incomplete"
    return "complete"


async def _after_complete(session: AsyncSession, ticket: Ticket, quote: Quote, now: datetime, identity) -> None:
    """P2.3 (Q2): a quote just became complete; maybe every asked vendor has answered now. The rfq is locked."""
    from app.supervisor import finalise as FIN
    row = await session.get(RfqVendor, quote.rfq_vendor_id)
    rfq = await session.get(Rfq, row.rfq_id)
    await FIN.maybe_recommend_early(session, identity, rfq, ticket, now)


async def mark_complete(session: AsyncSession, user_id: uuid.UUID, ticket: Ticket, quote_id: uuid.UUID,
                        note: str | None, identity=None) -> dict:
    quote, _, vendor = await _agent_quote(session, ticket, quote_id)
    fields = await _fields(session, quote)
    missing = [f for f in CHECK.REQUIRED_FIELDS if fields.get(f) is None or fields[f].value is None]
    if missing:
        raise PurchaseError(409, "fields_missing", "Fill these fields first: "
                            + ", ".join(CHECK.FIELD_LABELS[f] for f in missing) + ".",
                            details={"fields": missing})
    if quote.status == "complete":
        return {"quote_id": str(quote.id), "status": "complete", "changed": False}
    now = _now()
    still = [f for f, r in fields.items() if r.check_status == CHECK.REVIEW]
    quote.status, quote.completed_by, quote.completed_at, quote.updated_at = "complete", str(user_id), now, now
    note = (note or "").strip()[:MAX_REASON]
    await T.add_note(session, ticket, "work",
                     f"Quote from {_vendor_text(vendor)} marked complete by the finance agent."
                     + (f" Note: {note}" if note else ""), author_id=str(user_id), author_type="person")
    publish(session, "p2p.quote_marked_complete", ticket_number=ticket.ticket_number, vendor_code=vendor.vendor_code,
            quote_id=str(quote.id), confirmed_needs_review=still, flags=flag_list(quote.flags),
            note=F.mask_text(note) or None, by=str(user_id))
    log.info("quote_marked_complete", extra={"ticket": ticket.ticket_number})
    await _after_complete(session, ticket, quote, now, identity)
    await session.flush()
    return {"quote_id": str(quote.id), "status": "complete", "changed": True}
