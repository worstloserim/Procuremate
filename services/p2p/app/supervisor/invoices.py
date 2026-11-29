"""Supervisor, stage 9: the vendor's delivery + invoice email (docs/P2P_DESIGN.md section 4 stage 9, sections 6, 9,
10, 12, 13; Batch P3.1, owner decisions 28 Nov). Plain rules; the one AI step is app/agents/invoice_reader.py.

  receive_invoice()  Mail tool, inbound (simulator). Reference "PO/... / RT...": the RT finds the ticket and THIS
                     ticket's PO number must be in the reference. Sender rule, bank-details masking and PDF checks
                     as for PO replies, with one owner change (Q2, invoices only): the invoice PDF is STORED even when
                     it carries bank details (it is a financial record); its extracted text stays masked and only
                     finance agents can download it. A bank-detail CHANGE is only flagged.
                     Unknown or wrong reference (Q1): never attached to a guessed PO. If the sender is an active
                     vendor's registered quote email, the email is saved unlinked with a red flag and every active P2P
                     finance agent gets one email (the RT's assigned agent when the RT exists); otherwise refused.
  run_one()          the P2P worker (and the API's background try): invoice_read. The model reads the facts, plain
                     code checks them; then with the PO row locked:
                       duplicate (same vendor, same normalised number) -> NOT saved, agent alerted. Two arriving at
                       once for different POs: the unique index refuses the second inside a savepoint, and it takes
                       the same duplicate path (never a 500);
                       a second, different invoice for the PO -> saved as needs_review (second_invoice), no reminders;
                       the first invoice -> saved (complete | needs_review) and delivery.start() (Pending + reminders).
  correct_field() / correct_line()   the assigned agent fills or corrects values with a reason (source agent).
  mark_reviewed()    the assigned agent, once every check is ok: the flags turn grey ("Reviewed").
Events and logs: vendor codes, ids, counts, hashes; GSTIN and PAN masked; no bank data, address or email address.
Lock order: reminder -> purchase order -> ticket -> invoice. Nothing here commits except read_now().
"""
import asyncio
import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from ff_observability.request_id import set_request_id
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.invoice_reader import InvoiceContext, InvoiceRead, InvoiceReader
from app.clients.chat import ChatClient
from app.clients.identity import IdentityClient
from app.core.wiring import get_store
from app.events.publisher import publish
from app.mail import inbound as IN
from app.masterdata import fields as F
from app.masterdata import settings_data as C
from app.models import (EmailAttachment, EmailMessage, FinanceAgent, Invoice, InvoiceLine, PoLine, PurchaseOrder,
                        Reminder, Ticket, Vendor)
from app.settings import Settings, get_settings
from app.supervisor import delivery as DELIVERY
from app.tools import check as CHECK
from app.tools import mail as MAIL
from app.tools import ticket as T
from app.tools.errors import PurchaseError

log = logging.getLogger("p2p.invoices")

KINDS = ("invoice_read",)
KIND = "delivery_invoice"
MAX_REASON = 500
MAX_LINES = 20
# Flags that need a person: the invoice is needs_review until the agent marks it reviewed.
REVIEW_FLAGS = ("instruction_text_found", "blocked_text", "text_cut", "no_text", "pdf_encrypted",
                "pdf_too_many_pages", "pdf_unreadable", "pdf_no_text", "read_failed", "unreadable_answer",
                "second_invoice")
# Shown red until reviewed, but they do not change the status (owner, 28 Nov: a bank change is "only flagged").
NOTICE_FLAGS = ("bank_change_requested",)
# Always grey info lines: almost every invoice prints bank details (Q2: "contains bank details"); no GSTIN on record
# means nothing could be compared (P3.1 fix 2: grey; a real GSTIN mismatch is a failed field check, red).
INFO_FLAGS = ("bank_details_sent", "vendor_gstin_not_on_record")
FLAG_TEXT = {
    "instruction_text_found": "the email contains text that looks like instructions to the bot; the model did not "
                              "read it, so please read the invoice yourself and fill the fields",
    "blocked_text": "the email has text the input guard does not allow; please read it yourself",
    "text_cut": "the email was too long, so only the first part was read",
    "no_text": "the email has no text to read",
    "pdf_encrypted": "the PDF is password protected, so it could not be read",
    "pdf_too_many_pages": "the PDF has too many pages to read",
    "pdf_unreadable": "the PDF could not be read",
    "pdf_no_text": "the PDF has no text (a scan?); no OCR in this version, please read it yourself",
    "read_failed": "the model could not be reached after several tries; please fill the fields yourself",
    "unreadable_answer": "the model's answer could not be read twice; please fill the fields yourself",
    "second_invoice": "this is a second, different invoice for the same purchase order (no partial invoices yet)",
    "bank_change_requested": "the vendor asks to change bank details: never accepted by email; verify by phone on a "
                             "known number",
    "vendor_gstin_not_on_record": "the vendor has no GSTIN in master data, so the invoice GSTIN could not be compared",
    "bank_details_sent": "contains bank details (masked in the text; never shown or sent anywhere)",
    "unknown_po_reference": "the reference does not match this ticket's purchase order; not attached to any PO",
    "unknown_reference": "the reference does not name a ticket; not attached to any PO",
    "duplicate_invoice": "duplicate invoice: this vendor already sent this invoice number; it was not saved again",
    "ticket_closed": "the ticket was closed before the invoice was read",
    "replacement_delivery": "the vendor delivered again with the same invoice number (replacement or the rest of the "
                            "order); a new delivery confirmation round started",
}
FIELD_COLUMNS = {"invoice_number": "invoice_number", "invoice_date": "invoice_date", "vendor_gstin": "vendor_gstin",
                 "po_number": "po_number_on_invoice", "delivered_date": "delivered_date",
                 "taxable_total": "taxable_total", "gst_total": "gst_total", "grand_total": "grand_total",
                 "payment_days": "payment_days"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def flag_list(flags: dict | None) -> list[str]:
    return sorted(k for k, v in (flags or {}).items() if v)


def _vendor_text(vendor: Vendor) -> str:
    return f"{vendor.vendor_code} ({vendor.name})"


def reference(po: PurchaseOrder, ticket: Ticket) -> str:
    return f"{po.po_number} / {ticket.ticket_number}"


# ---------------------------------------------------------------- receive (Mail tool, inbound)
def _refuse(session, status: int, code: str, message: str, *, by, ticket_number=None) -> PurchaseError:
    publish(session, "p2p.vendor_reply_refused", reason=code, kind=KIND, ticket_number=ticket_number, by=str(by))
    log.info("vendor_reply_refused", extra={"reason": code})
    return PurchaseError(status, code, message, keep=True)


async def known_vendor(session: AsyncSession, from_address: str, settings: Settings,
                       prefer: uuid.UUID | None = None) -> Vendor | None:
    """Q1: the sender must be a known ACTIVE vendor contact (its registered quote email, rule A5)."""
    vendors = (await session.scalars(select(Vendor).where(Vendor.status == "active", Vendor.quote_email.is_not(None))
                                     .order_by(Vendor.vendor_code))).all()
    matches = [v for v in vendors if IN.sender_ok(from_address, v.quote_email, settings.public_domains())]
    sender = (from_address or "").strip().lower()
    exact = [v for v in matches if (v.quote_email or "").strip().lower() == sender]   # several vendors may share a domain
    preferred = [v for v in matches if v.id == prefer]
    return (preferred or exact or matches or [None])[0]


async def receive_invoice(session: AsyncSession, *, user_id: uuid.UUID, reference_text: str, from_address: str,
                          text: str | None, pdf: tuple[str, str, bytes] | None, request_id: str,
                          identity: IdentityClient, now: datetime | None = None,
                          settings: Settings | None = None) -> dict:
    """pdf = (file name, content type, bytes) or None. The same request id again returns the saved email (rule 12)."""
    settings, now = settings or get_settings(), now or _now()
    message_id = f"sim-in-{request_id}"
    existing = await session.scalar(select(EmailMessage).where(EmailMessage.message_id == message_id))
    if existing is not None:
        return {**await _email_view(session, existing), "created": False}
    body = IN.clean_text(text)
    if not body and pdf is None:
        raise PurchaseError(422, "empty_reply", "Paste the email text or attach the PDF.")

    found = IN.find_po_reference(reference_text)
    ticket = po = None
    if found is not None:
        po_number, number = found
        ticket = await session.scalar(select(Ticket).where(Ticket.ticket_number == number))
        po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == ticket.id).with_for_update()
                                  .execution_options(populate_existing=True)) if ticket else None
    linked = po is not None and po.po_number.upper() == found[0].upper()
    ticket_number = ticket.ticket_number if ticket else None
    if linked:
        if ticket.status in T.CLOSED:
            raise _refuse(session, 409, "closed_reference",
                          f"Ticket {ticket_number} is closed; emails are no longer accepted.", by=user_id,
                          ticket_number=ticket_number)
        vendor = await session.get(Vendor, po.vendor_id)
        if not IN.sender_ok(from_address, vendor.quote_email, settings.public_domains()):
            raise _refuse(session, 422, "sender_not_registered", f"The sender is not the registered quote email of "
                                                                 f"{vendor.vendor_code} (Data admin > Vendors).",
                          by=user_id, ticket_number=ticket_number)
    else:
        vendor = await known_vendor(session, from_address, settings, prefer=po.vendor_id if po else None)
        if vendor is None:
            raise _refuse(session, 422, "sender_not_registered", "The sender is not the registered quote email of "
                                                                 "any active vendor (Data admin > Vendors).",
                          by=user_id, ticket_number=ticket_number)

    pdf_result, raw = None, None
    if pdf is not None:
        file_name, _, raw = pdf
        try:
            IN.check_pdf(raw, file_name=file_name, max_mb=settings.quote_pdf_max_mb)
        except IN.PdfRefused as refused:
            raise _refuse(session, 413 if refused.code == "file_too_large" else 422, refused.code, str(refused),
                          by=user_id, ticket_number=ticket_number) from None
        pdf_result = await asyncio.to_thread(IN.read_pdf, raw, max_pages=settings.quote_pdf_max_pages)
    flags = {}
    if IN.bank_change_requested(body) or (pdf_result and IN.bank_change_requested(pdf_result.text)):
        flags["bank_change_requested"] = True
    body, bank_in_body = IN.mask_bank_details(body)
    pdf_text, bank_in_pdf = IN.mask_bank_details(pdf_result.text) if pdf_result else ("", False)
    if bank_in_body or bank_in_pdf:
        flags["bank_details_sent"] = True
    if pdf_result and pdf_result.problem:
        flags[f"pdf_{pdf_result.problem}"] = True
    if not linked:
        flags["unknown_po_reference" if ticket else "unknown_reference"] = True

    if ticket is not None:
        ticket = await session.scalar(select(Ticket).where(Ticket.id == ticket.id).with_for_update()
                                      .execution_options(populate_existing=True))
    sent = await session.get(EmailMessage, po.email_id) if linked and po.email_id else None
    mailbox = await C.get_value(session, C.MAILBOX)
    ref_text = IN.clean_text(reference_text)[:80]
    email = EmailMessage(message_id=message_id, direction="in", mail_mode="simulator", kind=KIND,
                         ticket_id=ticket.id if ticket else None, from_address=from_address.strip(),
                         to_addresses=[a for a in [(mailbox or {}).get("address")] if a],
                         subject=(f"Re: Purchase order {reference(po, ticket)}: delivered, invoice attached" if linked
                                  else f"Delivered, invoice attached: {ref_text}"),
                         body=body, status="received", vendor_id=vendor.id,
                         in_reply_to=sent.message_id if sent else None, received_by=user_id, flags=flags, sent_at=now)
    session.add(email)
    await session.flush()
    if pdf_result is not None:
        # Q2 (owner 28 Nov, invoices only): the PDF is kept even with bank details; the text stays masked.
        key = f"invoices/{ticket_number or 'unmatched'}/{email.id}.pdf"
        await get_store().put(key, raw)
        session.add(EmailAttachment(email_id=email.id, file_name=IN.clean_text(pdf[0])[:200] or "invoice.pdf",
                                    content_type="application/pdf", size_bytes=pdf_result.size,
                                    sha256=pdf_result.sha256, pages=pdf_result.pages, extracted_text=pdf_text or None,
                                    problem=pdf_result.problem, stored=True, storage_key=key))
    hashes = [pdf_result.sha256] if pdf_result else []
    if linked:
        session.add(Reminder(kind="invoice_read", ticket_id=ticket.id, email_id=email.id, po_id=po.id, seq=1,
                             due_at=now))
        publish(session, "p2p.invoice_received", message_id=message_id, mail_mode="simulator",
                ticket_number=ticket_number, po_number=po.po_number, vendor_code=vendor.vendor_code,
                has_text=bool(body), attachment_sha256=hashes, pdf_stored=pdf_result is not None,
                flags=flag_list(flags), received_by=str(user_id))
        log.info("invoice_received", extra={"ticket": ticket_number, "has_pdf": pdf_result is not None})
    else:
        emailed = await _alert_unmatched(session, identity, email, ticket, vendor, ref_text)
        publish(session, "p2p.invoice_unmatched", message_id=message_id, mail_mode="simulator",
                ticket_number=ticket_number, vendor_code=vendor.vendor_code,
                reason="unknown_po_reference" if ticket else "unknown_reference", attachment_sha256=hashes,
                agents_emailed=emailed, flags=flag_list(flags), received_by=str(user_id))
        log.info("invoice_unmatched", extra={"has_ticket": ticket is not None, "agents_emailed": emailed})
    await session.flush()
    return {**await _email_view(session, email), "created": True}


async def p2p_agents(session: AsyncSession, identity: IdentityClient) -> list[dict]:
    """Every active finance agent with the P2P skill whose role Identity confirms (IdentityUnavailable: fail closed)."""
    people = {p["id"]: p for p in await identity.finance_agents()}
    rows = (await session.scalars(select(FinanceAgent).where(FinanceAgent.status == "active",
                                                             FinanceAgent.p2p_skill.is_(True)))).all()
    return [{"user_id": str(a.user_id), "email": people[str(a.user_id)]["email"],
             "full_name": people[str(a.user_id)]["full_name"]} for a in rows if str(a.user_id) in people]


async def _alert_unmatched(session: AsyncSession, identity: IdentityClient, email: EmailMessage,
                           ticket: Ticket | None, vendor: Vendor, ref_text: str) -> int:
    """Q1: once per email. The RT's assigned agent when the RT exists (plus a work note), else every active P2P
    finance agent. Returns how many agents were emailed."""
    from app.supervisor import rfq as RFQ
    text = (f"An email from vendor {_vendor_text(vendor)} says the item is delivered and carries an invoice, but its "
            f"reference \"{F.mask_text(ref_text)}\" does not match "
            + (f"the purchase order of {ticket.ticket_number}." if ticket else "any ticket.")
            + " It was saved in the Mail simulator and NOT attached to any purchase order. Please ask the vendor to "
              "send it again with the reference from the purchase order email (\"PO... / RT...\").")
    recipients = []
    if ticket is not None:
        await T.add_note(session, ticket, "work", text, author_id=T.BOT, author_type="bot",
                         on_behalf_of=ticket.requester_id)
        agent = await RFQ._agent(identity, ticket)
        recipients = [agent] if agent else []
    if not recipients:
        recipients = await p2p_agents(session, identity)
    if recipients:
        await MAIL.send(session, kind="invoice_unmatched", to=recipients,
                        subject="Vendor invoice email with an unknown reference", body=text, ticket=ticket)
    return len(recipients)


async def _email_view(session: AsyncSession, email: EmailMessage) -> dict:
    ticket = await session.get(Ticket, email.ticket_id) if email.ticket_id else None
    vendor = await session.get(Vendor, email.vendor_id) if email.vendor_id else None
    invoice = await session.scalar(select(Invoice).where(Invoice.email_id == email.id))
    po = await session.get(PurchaseOrder, invoice.po_id) if invoice else None
    if po is None and ticket is not None and not (email.flags or {}).get("unknown_po_reference"):
        po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.ticket_id == ticket.id))
    flags = flag_list(email.flags)
    unmatched = "unknown_po_reference" in flags or "unknown_reference" in flags
    has_pdf = await session.scalar(select(EmailAttachment.id).where(EmailAttachment.email_id == email.id)
                                   .limit(1)) is not None
    return {"message_id": email.message_id, "email_id": str(email.id), "kind": KIND,
            "ticket_number": ticket.ticket_number if ticket else None,
            "po_number": po.po_number if po and not unmatched else None,
            "vendor_code": vendor.vendor_code if vendor else None,
            "invoice_status": "unmatched" if unmatched else (invoice.status if invoice else "reading"),
            "invoice_id": str(invoice.id) if invoice else None, "flags": flags, "has_pdf": has_pdf}


async def read_now(email_id: uuid.UUID, request_id: str | None) -> None:
    """The API's one try right after the email is saved; the worker picks up anything left. Never raises."""
    from app.db import SessionLocal
    if request_id:
        set_request_id(request_id)
    try:
        async with SessionLocal() as session:
            reminder_id = await session.scalar(select(Reminder.id).where(
                Reminder.email_id == email_id, Reminder.kind == "invoice_read", Reminder.status == "due"))
            if reminder_id is not None:
                await run_one(session, reminder_id, _now(), get_settings())
                await session.commit()
    except Exception:
        log.exception("invoice_read_now_failed")


# ---------------------------------------------------------------- read (P2P worker)
_LIMITS = {"quantity": (Decimal("999999999.999"), Decimal("0.001")),
           "unit_price": (Decimal("999999999999.99"), Decimal("0.01")),
           "gst_percent": (Decimal("999.99"), Decimal("0.01")),
           "money": (Decimal("999999999999.99"), Decimal("0.01"))}


def _fit(value, kind: str) -> Decimal | None:
    """A model number that fits the column, else None (the value then shows as missing for the agent)."""
    if value is None:
        return None
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        return None
    top, step = _LIMITS[kind]
    if not d.is_finite() or abs(d) > top or d != d.quantize(step):
        return None
    return d


def _checks_json(checks: dict) -> dict:
    return {k: {"source": c.source, "check": c.check, "reason": c.reason} for k, c in checks.items()}


def _status(ok: bool, flags: dict, reviewed: bool) -> str:
    if not ok:
        return "needs_review"
    if any((flags or {}).get(f) for f in REVIEW_FLAGS) and not reviewed:
        return "needs_review"
    return "complete"


async def _source_text(session: AsyncSession, email: EmailMessage) -> tuple[str, str]:
    attachments = (await session.scalars(select(EmailAttachment).where(EmailAttachment.email_id == email.id)
                                         .order_by(EmailAttachment.created_at))).all()
    return email.body or "", "\n".join(a.extracted_text or "" for a in attachments)


def _context(po: PurchaseOrder, vendor: Vendor, now: datetime) -> InvoiceContext:
    from app.supervisor.purchase_order import india_date
    return InvoiceContext(po_number=po.po_number, po_date=po.po_date, today=india_date(now),
                          master_gstin=vendor.gstin, payment_days=CHECK.payment_days(po.payment_terms))


def _empty(settings: Settings, ctx: InvoiceContext) -> tuple[dict, list, dict, list]:
    """Nothing was read by the model: every value missing; the agent fills them (payment days from the PO)."""
    header = {"payment_days": ctx.payment_days}
    checks, line_checks, _ = CHECK.check_invoice(header, [], agent_set=set(), source_text="", po_number=ctx.po_number,
                                                 po_date=ctx.po_date, today=ctx.today, master_gstin=ctx.master_gstin,
                                                 gst_rates=settings.gst_rates(),
                                                 tolerance_inr=settings.invoice_sum_tolerance_inr)
    return header, [], checks, line_checks


async def run_one(session: AsyncSession, reminder_id: int, now: datetime, settings: Settings,
                  identity: IdentityClient | None = None, reader: InvoiceReader | None = None) -> int:
    reminder = await session.scalar(select(Reminder).where(Reminder.id == reminder_id)
                                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if reminder is None or reminder.status != "due":
        return 0                                     # another reader has it, or it is done
    email = await session.get(EmailMessage, reminder.email_id) if reminder.email_id else None
    po = await session.get(PurchaseOrder, reminder.po_id) if reminder.po_id else None
    if email is None or po is None or await session.scalar(select(Invoice.id).where(Invoice.email_id == email.id)):
        reminder.status, reminder.done_at = "cancelled", now
        return 0
    ticket = await session.get(Ticket, reminder.ticket_id)
    vendor = await session.get(Vendor, po.vendor_id)
    flags = dict(email.flags or {})
    ctx = _context(po, vendor, now)
    if ticket.status in T.CLOSED:
        flags["ticket_closed"] = True
        email.flags = flags
        await T.add_note(session, ticket, "work", f"An invoice email for {po.po_number} came after the ticket was "
                                                  "closed; it was not read.", author_id=T.BOT, author_type="bot",
                         on_behalf_of=ticket.requester_id)
        reminder.status, reminder.done_at = "cancelled", now
        return 0
    email_text, pdf_text = await _source_text(session, email)
    reader = reader or InvoiceReader(ChatClient(), settings)
    # The model call runs while only this reminder row is locked (as for quotes and PO replies).
    result: InvoiceRead = await reader.read(email_text=email_text, pdf_text=pdf_text, context=ctx, flags=flags)
    flags = {**flags, **(result.flags or {})}
    if result.outcome == "unavailable":
        if reminder.seq < settings.quote_read_max_attempts:      # seq counts the tries of this read
            reminder.seq += 1
            reminder.due_at = now + timedelta(minutes=settings.quote_read_retry_minutes)   # stays due
            publish(session, "p2p.invoice_read_failed", ticket_number=ticket.ticket_number, attempt=reminder.seq - 1,
                    will_retry=True)
            log.info("invoice_read_retry", extra={"ticket": ticket.ticket_number, "attempt": reminder.seq - 1})
            await session.flush()
            return 1
        flags["read_failed"] = True
        publish(session, "p2p.invoice_read_failed", ticket_number=ticket.ticket_number, attempt=reminder.seq,
                will_retry=False)
    elif result.outcome == "blocked":
        flags["instruction_text_found" if result.reason == "PROMPT_INJECTION" else "blocked_text"] = True
    elif result.outcome == "no_text":
        flags["no_text"] = True
    elif result.outcome == "unparsed":
        flags["unreadable_answer"] = True

    if result.outcome == "read":
        header, lines, checks, line_checks = result.header, result.lines, result.header_checks, result.line_checks
    else:
        header, lines, checks, line_checks = _empty(settings, ctx)

    # the result is saved: lock in the usual order
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.id == po.id).with_for_update()
                              .execution_options(populate_existing=True))
    ticket = await session.scalar(select(Ticket).where(Ticket.id == ticket.id).with_for_update()
                                  .execution_options(populate_existing=True))
    from app.supervisor import match as MATCH
    ex = await MATCH.open_exception(session, ticket.id, lock=True)       # P3.2: an open EX changes the rules
    current = await MATCH.current_invoice(session, po.id) if ex is not None else None
    # A replacement (return) or the rest of a short delivery comes with a new delivery round.
    new_round = ex is not None and (ex.kind == "return" or (ex.kind == "short" and ex.rest_expected))
    norm = CHECK.normalise_ref(header.get("invoice_number"))
    if norm:
        # the live invoice with this number first; a superseded one only when there is no other
        original = await session.scalar(select(Invoice).where(Invoice.vendor_id == po.vendor_id,
                                                              Invoice.invoice_number_norm == norm)
                                        .order_by((Invoice.status == "superseded").asc(),
                                                  Invoice.created_at.desc()).limit(1))
        if current is not None and original is not None and original.id == current.id and new_round:
            # Owner, 28 Nov: the same invoice is REUSED when its number is the same; the duplicate rule must not
            # block a replacement round.
            return await _replacement(session, identity, reminder, email, ticket, po, vendor, current, ex, flags,
                                      now, settings)
        # While an EX is open, an invoice for THIS PO (same number or not) is the corrected invoice; anywhere else
        # the same vendor number is a duplicate (P3.1 rule; a set-aside invoice still counts, owner 29 Nov).
        if original is not None and not (current is not None and original.po_id == po.id
                                         and original.status in ("complete", "needs_review", "superseded")
                                         and not (original.flags or {}).get("second_invoice")):
            return await _duplicate(session, identity, reminder, email, ticket, po, vendor, header, original, flags,
                                    now)
    corrected = ex is not None and current is not None
    second = not corrected and await session.scalar(select(Invoice.id).where(Invoice.po_id == po.id)
                                                    .limit(1)) is not None
    if second:
        flags["second_invoice"] = True
    invoice = _new_invoice(po, ticket, email, header, lines, checks, line_checks, flags, result.model, settings,
                           first=not second and not corrected)
    try:
        async with session.begin_nested():            # the unique index is the last word on duplicates
            if corrected:                             # P3.2: the corrected invoice replaces the current one
                current.status, current.updated_at = "superseded", now
                await session.flush()
            session.add(invoice)
            await session.flush()
            for row in _new_lines(invoice, lines, line_checks):
                session.add(row)
            if corrected:
                current.superseded_by = invoice.id
            await session.flush()
    except IntegrityError:
        log.info("invoice_duplicate_race", extra={"ticket": ticket.ticket_number})
        if corrected:
            await session.refresh(current)
        original = await session.scalar(select(Invoice).where(Invoice.vendor_id == po.vendor_id,
                                                              Invoice.invoice_number_norm == norm,
                                                              Invoice.status != "superseded"))
        return await _duplicate(session, identity, reminder, email, ticket, po, vendor, header, original, flags, now)

    await T.add_note(session, ticket, "work", _work_note(vendor, po, invoice, checks, flags),
                     author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    if corrected:
        await _superseded(session, ticket, po, vendor, current, invoice, ex)
        if new_round:
            await _start_round(session, ticket, po, invoice, ex, email, now, settings)
        else:
            await MATCH.maybe_run(session, ticket, po, trigger="corrected_invoice", settings=settings,
                                  identity=identity, now=now)
    elif second:
        from app.supervisor import rfq as RFQ
        agent = await RFQ._agent(identity or IdentityClient(), ticket)
        if agent:
            await MAIL.send(session, kind="invoice_second", to=[agent],
                            subject=f"{ticket.ticket_number}: a second invoice for {po.po_number}",
                            body=f"Vendor {_vendor_text(vendor)} sent a second, different invoice for {po.po_number}. "
                                 "It was saved as needs review; partial invoices are not handled yet.", ticket=ticket)
    else:
        await DELIVERY.start(session, ticket, po, invoice, now, settings)
    publish(session, "p2p.invoice_read", ticket_number=ticket.ticket_number, po_number=po.po_number,
            vendor_code=vendor.vendor_code, invoice_id=str(invoice.id), status=invoice.status, outcome=result.outcome,
            invoice_number=F.mask_text(invoice.invoice_number), grand_total=_money_text(invoice.grand_total),
            checks={k: c.check for k, c in checks.items()}, sources={k: c.source for k, c in checks.items()},
            lines=len(lines), flags=flag_list(flags), model=result.model, second_invoice=second,
            starts_confirmation=invoice.starts_confirmation, corrected_invoice=corrected,
            due_date=invoice.due_date.isoformat() if invoice.due_date else None)
    log.info("invoice_read", extra={"ticket": ticket.ticket_number, "status": invoice.status,
                                    "outcome": result.outcome, "second_invoice": second})
    reminder.status, reminder.done_at = "done", now
    await session.flush()
    return 1


def _money_text(value: Decimal | None) -> str | None:
    return CHECK.plain(value) if value is not None else None


def _due(invoice_date: date | None, days: int | None) -> date | None:
    return invoice_date + timedelta(days=days) if invoice_date and days is not None else None


def _new_invoice(po, ticket, email, header, lines, checks, line_checks, flags, model, settings, *, first) -> Invoice:
    values = {
        "invoice_number": (header.get("invoice_number") or "").strip()[:50] or None,
        "invoice_date": header.get("invoice_date"),
        "vendor_gstin": (header.get("vendor_gstin") or "").strip().upper()[:20] or None,
        "po_number_on_invoice": (header.get("po_number") or "").strip()[:50] or None,
        "delivered_date": header.get("delivered_date"),
        "taxable_total": _fit(header.get("taxable_total"), "money"),
        "gst_total": _fit(header.get("gst_total"), "money"),
        "grand_total": _fit(header.get("grand_total"), "money"),
        "payment_days": header.get("payment_days"),
    }
    for key, column in (("taxable_total", "taxable_total"), ("gst_total", "gst_total"),
                        ("grand_total", "grand_total")):
        if header.get(key) is not None and values[column] is None:
            checks[key] = CHECK.FieldCheck(None, "model", CHECK.REVIEW, "not a valid amount")
    ok = CHECK.invoice_ok(checks, line_checks)
    return Invoice(po_id=po.id, ticket_id=ticket.id, vendor_id=po.vendor_id, email_id=email.id,
                   status=_status(ok, flags, reviewed=False), invoice_number_norm=CHECK.normalise_ref(
                       values["invoice_number"]), due_date=_due(values["invoice_date"], values["payment_days"]),
                   checks=_checks_json(checks), flags={k: v for k, v in flags.items() if v}, model=model,
                   starts_confirmation=first, **values)


def _new_lines(invoice: Invoice, lines: list[dict], line_checks: list[dict]) -> list[InvoiceLine]:
    rows = []
    for i, (line, c) in enumerate(zip(lines[:MAX_LINES], line_checks[:MAX_LINES]), start=1):
        values = {"quantity": _fit(line.get("quantity"), "quantity"),
                  "unit_price": _fit(line.get("unit_price"), "unit_price"),
                  "gst_percent": _fit(line.get("gst_percent"), "gst_percent")}
        c = dict(c)
        for name, value in values.items():
            if line.get(name) is not None and value is None:
                c[name] = CHECK.FieldCheck(None, "model", CHECK.REVIEW, "not a valid number")
        rows.append(InvoiceLine(invoice_id=invoice.id, line_no=i,
                                description=(line.get("description") or "").strip()[:200] or None,
                                checks=_checks_json(c), **values))
    return rows


async def _duplicate(session, identity, reminder, email, ticket, po, vendor, header, original: Invoice | None,
                     flags, now) -> int:
    """Block it, alert the agent, store no second invoice (owner, 28 Nov). The email itself stays as a record."""
    from app.supervisor import rfq as RFQ
    email.flags = {**dict(email.flags or {}), **{k: v for k, v in flags.items() if k.startswith(("bank_", "pdf_"))},
                   "duplicate_invoice": True}
    original_ticket = await session.get(Ticket, original.ticket_id) if original else None
    number = (header.get("invoice_number") or "").strip()
    where = f" (already saved on {original_ticket.ticket_number})" if original_ticket else ""
    text = (f"Duplicate invoice blocked: vendor {_vendor_text(vendor)} already sent invoice {number}{where}. "
            "It was not saved again. Please check with the vendor before anything is paid.")
    await T.add_note(session, ticket, "work", text, author_id=T.BOT, author_type="bot",
                     on_behalf_of=ticket.requester_id)
    agent = await RFQ._agent(identity or IdentityClient(), ticket)
    if agent:
        await MAIL.send(session, kind="invoice_duplicate", to=[agent],
                        subject=f"{ticket.ticket_number}: duplicate invoice blocked", body=text, ticket=ticket)
    publish(session, "p2p.invoice_duplicate", ticket_number=ticket.ticket_number, po_number=po.po_number,
            vendor_code=vendor.vendor_code, invoice_number=F.mask_text(number),
            original_invoice_id=str(original.id) if original else None,
            original_ticket_number=original_ticket.ticket_number if original_ticket else None,
            agent_emailed=agent is not None)
    log.info("invoice_duplicate", extra={"ticket": ticket.ticket_number})
    reminder.status, reminder.done_at = "done", now
    await session.flush()
    return 1


async def _replacement(session, identity, reminder, email, ticket, po, vendor, current: Invoice, ex, flags,
                       now, settings) -> int:
    """P3.2: the vendor's "Delivered, invoice attached" again with the SAME invoice number while a return (or the
    rest of a short delivery) is open: no new invoice row; the email is linked to the current invoice and a new
    confirmation round starts."""
    from app.supervisor import exceptions as EXC
    email.flags = {**dict(email.flags or {}), **{k: v for k, v in flags.items() if k.startswith(("bank_", "pdf_"))},
                   "replacement_delivery": True}
    started = await EXC.start_round(session, ticket, po, current, ex, now, settings, email=email)
    publish(session, "p2p.invoice_reused", ticket_number=ticket.ticket_number, po_number=po.po_number,
            vendor_code=vendor.vendor_code, invoice_id=str(current.id), round_started=started)
    log.info("invoice_reused", extra={"ticket": ticket.ticket_number, "round_started": started})
    reminder.status, reminder.done_at = "done", now
    await session.flush()
    return 1


async def _superseded(session, ticket: Ticket, po: PurchaseOrder, vendor: Vendor, old: Invoice, new: Invoice,
                      ex) -> None:
    ex_ticket = await session.get(Ticket, ex.ex_ticket_id)
    text = (f"Corrected invoice from {_vendor_text(vendor)} for {po.po_number}: invoice {new.invoice_number or '-'} "
            f"replaces invoice {old.invoice_number or '-'} (kept as superseded).")
    for t in (ticket, ex_ticket):
        await T.add_note(session, t, "work", text, author_id=T.BOT, author_type="bot", on_behalf_of=ticket.requester_id)
    publish(session, "p2p.invoice_superseded", ticket_number=ticket.ticket_number, po_number=po.po_number,
            vendor_code=vendor.vendor_code, old_invoice_id=str(old.id), new_invoice_id=str(new.id),
            new_status=new.status, ex_ticket_number=ex_ticket.ticket_number)
    log.info("invoice_superseded", extra={"ticket": ticket.ticket_number})


async def _start_round(session, ticket, po, invoice, ex, email, now, settings) -> None:
    from app.supervisor import exceptions as EXC
    await EXC.start_round(session, ticket, po, invoice, ex, now, settings, email=email)


def _work_note(vendor: Vendor, po: PurchaseOrder, invoice: Invoice, checks: dict, flags: dict) -> str:
    parts = [f"Invoice from {_vendor_text(vendor)} for {po.po_number} received: "
             f"{'needs review' if invoice.status == 'needs_review' else 'complete'}."]
    if invoice.invoice_number:
        parts.append(f"Invoice {invoice.invoice_number}.")
    if invoice.grand_total is not None:
        parts.append(f"Grand total {CHECK.inr(invoice.grand_total)} including GST.")
    if invoice.due_date:
        parts.append(f"Due on {invoice.due_date.strftime('%d %b %Y')}.")
    review = [CHECK.INVOICE_LABELS.get(k, k) for k, c in checks.items() if c.check != CHECK.OK]
    if review:
        parts.append("Please check: " + ", ".join(review) + ".")
    for flag in flag_list(flags):
        if flag in FLAG_TEXT and flag not in INFO_FLAGS:
            parts.append(FLAG_TEXT[flag][0].upper() + FLAG_TEXT[flag][1:] + ".")
    return " ".join(parts)


# ---------------------------------------------------------------- agent review (assigned agent only)
async def _agent_invoice(session: AsyncSession, agent_id: uuid.UUID, number: str,
                         invoice_id: uuid.UUID) -> tuple[Ticket, PurchaseOrder, Invoice, Vendor]:
    from app.supervisor import finalise as FIN
    from app.tickets import views as V
    ticket = await V.get_ticket(session, number)
    invoice = await session.scalar(select(Invoice).where(Invoice.id == invoice_id, Invoice.ticket_id == ticket.id))
    if invoice is None:
        raise PurchaseError(404, "invoice_not_found", "This invoice does not belong to the ticket.")
    po = await session.scalar(select(PurchaseOrder).where(PurchaseOrder.id == invoice.po_id).with_for_update()
                              .execution_options(populate_existing=True))
    ticket = await V.get_ticket(session, number, lock=True)
    FIN._assigned_only(ticket, agent_id)
    if ticket.status in T.CLOSED:
        raise PurchaseError(409, "ticket_closed", f"Ticket {ticket.ticket_number} is {ticket.status}.")
    invoice = await session.scalar(select(Invoice).where(Invoice.id == invoice_id).with_for_update()
                                   .execution_options(populate_existing=True))
    if invoice.status in ("superseded", "set_aside"):        # P3.2: kept as a record, no longer worked on
        raise PurchaseError(409, f"invoice_{invoice.status}",
                            f"This invoice is {invoice.status.replace('_', ' ')}; it is kept as a record only.")
    return ticket, po, invoice, await session.get(Vendor, invoice.vendor_id)


async def _match_after(session: AsyncSession, ticket: Ticket, po: PurchaseOrder, invoice: Invoice, trigger: str,
                       settings: Settings, now: datetime) -> None:
    """P3.2: an agent change that makes the invoice complete may complete the three-way match (PO locked above)."""
    if invoice.status == "complete":
        from app.supervisor import match as MATCH
        await MATCH.maybe_run(session, ticket, po, trigger=trigger, settings=settings, now=now)


def _reason(reason: str | None) -> str:
    reason = " ".join((reason or "").split())
    if not reason or len(reason) > MAX_REASON:
        raise PurchaseError(422, "reason_required", f"Give a reason (at most {MAX_REASON} characters).")
    return reason


def _header_value(field: str, raw: str):
    """The agent's value, typed; ValueError with a plain message when it is wrong."""
    text = str(raw or "").strip()
    if field in ("invoice_number", "po_number"):
        if not text or len(text) > 50:
            raise ValueError("1 to 50 characters")
        return text
    if field == "vendor_gstin":
        value = text.upper()
        if not CHECK._GSTIN_RE.match(value):
            raise ValueError("not a valid GSTIN (15 characters, e.g. 27AAACT1234A1Z5)")
        return value
    if field in ("invoice_date", "delivered_date"):
        try:
            return date.fromisoformat(text)
        except ValueError:
            raise ValueError("must be a date like 2026-12-05") from None
    if field in ("taxable_total", "gst_total", "grand_total"):
        return F.money(text.replace("₹", ""))
    if field == "payment_days":
        return F.whole(365)(text)
    raise ValueError("unknown field")


def _line_value(field: str, raw: str):
    text = str(raw or "").strip()
    if field == "description":
        if not text or len(text) > 200:
            raise ValueError("1 to 200 characters")
        return text
    try:
        value = Decimal(text.replace(",", "").rstrip("%").strip())
    except InvalidOperation:
        raise ValueError("must be a number") from None
    kind = "money" if field == "unit_price" else field
    fitted = _fit(value, kind)
    if fitted is None or fitted < 0:
        raise ValueError("not a valid number")
    return fitted


def _shown(value) -> str:
    if value is None:
        return "empty"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return CHECK.plain(value)
    return str(value)


async def recheck(session: AsyncSession, invoice: Invoice, po: PurchaseOrder, vendor: Vendor, now: datetime,
                  settings: Settings) -> tuple[dict, list]:
    """Run every check again on the stored values (after an agent change). Agent values skip only the evidence rule."""
    lines = (await session.scalars(select(InvoiceLine).where(InvoiceLine.invoice_id == invoice.id)
                                   .order_by(InvoiceLine.line_no))).all()
    stored = invoice.checks or {}
    agent_set = {k for k, c in stored.items() if c.get("source") == "agent"}
    for line in lines:
        agent_set |= {f"line:{line.line_no}:{k}" for k, c in (line.checks or {}).items() if c.get("source") == "agent"}
    ctx = _context(po, vendor, now)
    days = invoice.payment_days if "payment_days" in agent_set else ctx.payment_days
    header = {"invoice_number": invoice.invoice_number, "invoice_date": invoice.invoice_date,
              "vendor_gstin": invoice.vendor_gstin, "po_number": invoice.po_number_on_invoice,
              "delivered_date": invoice.delivered_date, "taxable_total": invoice.taxable_total,
              "gst_total": invoice.gst_total, "grand_total": invoice.grand_total, "payment_days": days}
    values = [{"description": l.description, "quantity": l.quantity, "unit_price": l.unit_price,
               "gst_percent": l.gst_percent} for l in lines]
    email = await session.get(EmailMessage, invoice.email_id)
    email_text, pdf_text = await _source_text(session, email)
    checks, line_checks, info = CHECK.check_invoice(
        header, values, agent_set=agent_set, source_text=f"{email_text}\n{pdf_text}", po_number=po.po_number,
        po_date=po.po_date, today=ctx.today, master_gstin=ctx.master_gstin, gst_rates=settings.gst_rates(),
        tolerance_inr=settings.invoice_sum_tolerance_inr)
    invoice.payment_days = days
    invoice.due_date = _due(invoice.invoice_date, days)
    invoice.checks = _checks_json(checks)
    for line, c in zip(lines, line_checks):
        line.checks = _checks_json(c)
    flags = {k: v for k, v in (invoice.flags or {}).items() if k != "vendor_gstin_not_on_record"} | info
    invoice.flags = flags
    ok = CHECK.invoice_ok(checks, line_checks)
    invoice.status = _status(ok, flags, reviewed=invoice.reviewed_at is not None)
    invoice.updated_at = now
    return checks, line_checks


async def correct_field(session: AsyncSession, agent_id: uuid.UUID, number: str, invoice_id: uuid.UUID, field: str,
                        raw_value: str, reason: str, *, settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    if field not in CHECK.INVOICE_FIELDS:
        raise PurchaseError(422, "unknown_field", f"{field} is not an invoice field.")
    reason = _reason(reason)
    try:
        value = _header_value(field, raw_value)
    except ValueError as error:
        raise PurchaseError(422, "invalid_value", f"{CHECK.INVOICE_LABELS[field]}: {error}.") from None
    ticket, po, invoice, vendor = await _agent_invoice(session, agent_id, number, invoice_id)
    now = _now()
    column = FIELD_COLUMNS[field]
    old = getattr(invoice, column)
    if field == "invoice_number":
        norm = CHECK.normalise_ref(value)
        other = await session.scalar(select(Invoice.id).where(Invoice.vendor_id == invoice.vendor_id,
                                                              Invoice.invoice_number_norm == norm,
                                                              Invoice.id != invoice.id))
        if other is not None:
            raise PurchaseError(409, "duplicate_invoice", f"Vendor {vendor.vendor_code} already has an invoice with "
                                                          f"the number {value}.")
        invoice.invoice_number_norm = norm
    setattr(invoice, column, value)
    invoice.checks = {**(invoice.checks or {}), field: {"source": "agent", "check": CHECK.OK, "reason": None}}
    invoice.reviewed_at = invoice.reviewed_by = None          # a change is reviewed again
    try:
        async with session.begin_nested():
            await session.flush()
    except IntegrityError:
        raise PurchaseError(409, "duplicate_invoice", f"Vendor {vendor.vendor_code} already has an invoice with the "
                                                      f"number {value}.") from None
    await recheck(session, invoice, po, vendor, now, settings)
    await T.add_note(session, ticket, "work",
                     f"{CHECK.INVOICE_LABELS[field]} on the invoice from {_vendor_text(vendor)} set to "
                     f"{_shown(value)} (was {_shown(old)}). Reason: {reason}",
                     author_id=str(agent_id), author_type="person")
    masked = F.mask_id if field == "vendor_gstin" else (lambda v: v)
    publish(session, "p2p.invoice_field_corrected", ticket_number=ticket.ticket_number, po_number=po.po_number,
            vendor_code=vendor.vendor_code, invoice_id=str(invoice.id), field=field,
            old_value=masked(_shown(old)) if old is not None else None, new_value=masked(_shown(value)),
            reason=F.mask_text(reason), by=str(agent_id), invoice_status=invoice.status)
    log.info("invoice_field_corrected", extra={"ticket": ticket.ticket_number, "field": field})
    await session.flush()
    await _match_after(session, ticket, po, invoice, "invoice_corrected", settings, now)
    return {"invoice_id": str(invoice.id), "status": invoice.status, "field": field, "value": _shown(value)}


async def correct_line(session: AsyncSession, agent_id: uuid.UUID, number: str, invoice_id: uuid.UUID, line_no: int,
                       field: str, raw_value: str, reason: str, *, settings: Settings | None = None) -> dict:
    """Corrects one value of a line; line_no = the next number adds a line (the model read none, or too few)."""
    settings = settings or get_settings()
    if field not in CHECK.LINE_FIELDS:
        raise PurchaseError(422, "unknown_field", f"{field} is not an invoice line field.")
    reason = _reason(reason)
    try:
        value = _line_value(field, raw_value)
    except ValueError as error:
        raise PurchaseError(422, "invalid_value", f"{CHECK.INVOICE_LABELS[field]}: {error}.") from None
    ticket, po, invoice, vendor = await _agent_invoice(session, agent_id, number, invoice_id)
    now = _now()
    line = await session.scalar(select(InvoiceLine).where(InvoiceLine.invoice_id == invoice.id,
                                                          InvoiceLine.line_no == line_no))
    if line is None:
        count = await session.scalar(select(func.count()).select_from(InvoiceLine)
                                     .where(InvoiceLine.invoice_id == invoice.id))
        if line_no != count + 1 or line_no > MAX_LINES:
            raise PurchaseError(404, "line_not_found", f"The invoice has no line {line_no}.")
        line = InvoiceLine(invoice_id=invoice.id, line_no=line_no, checks={})
        session.add(line)
    old = getattr(line, field)
    setattr(line, field, value)
    line.checks = {**(line.checks or {}), field: {"source": "agent", "check": CHECK.OK, "reason": None}}
    invoice.reviewed_at = invoice.reviewed_by = None
    await session.flush()
    await recheck(session, invoice, po, vendor, now, settings)
    await T.add_note(session, ticket, "work",
                     f"Invoice line {line_no} {CHECK.INVOICE_LABELS[field]} from {_vendor_text(vendor)} set to "
                     f"{_shown(value)} (was {_shown(old)}). Reason: {reason}",
                     author_id=str(agent_id), author_type="person")
    publish(session, "p2p.invoice_field_corrected", ticket_number=ticket.ticket_number, po_number=po.po_number,
            vendor_code=vendor.vendor_code, invoice_id=str(invoice.id), field=f"line:{line_no}:{field}",
            old_value=_shown(old) if old is not None else None, new_value=_shown(value),
            reason=F.mask_text(reason), by=str(agent_id), invoice_status=invoice.status)
    log.info("invoice_field_corrected", extra={"ticket": ticket.ticket_number, "field": f"line_{field}"})
    await session.flush()
    await _match_after(session, ticket, po, invoice, "invoice_corrected", settings, now)
    return {"invoice_id": str(invoice.id), "status": invoice.status, "line_no": line_no, "field": field,
            "value": _shown(value)}


async def mark_reviewed(session: AsyncSession, agent_id: uuid.UUID, number: str, invoice_id: uuid.UUID,
                        note: str | None, *, settings: Settings | None = None) -> dict:
    settings = settings or get_settings()
    ticket, po, invoice, vendor = await _agent_invoice(session, agent_id, number, invoice_id)
    now = _now()
    checks, line_checks = await recheck(session, invoice, po, vendor, now, settings)
    failing = [CHECK.INVOICE_LABELS.get(k, k) for k, c in checks.items() if c.check != CHECK.OK]
    failing += [f"line {i} {CHECK.INVOICE_LABELS[k]}" for i, c in enumerate(line_checks, start=1)
                for k, v in c.items() if v.check != CHECK.OK]
    if failing:
        raise PurchaseError(409, "checks_failing", "Fill or correct these first: " + ", ".join(failing) + ".",
                            details={"fields": failing})
    if invoice.reviewed_at is not None and invoice.status == "complete":
        return {"invoice_id": str(invoice.id), "status": "complete", "changed": False}
    note = " ".join((note or "").split())[:MAX_REASON]
    invoice.reviewed_by, invoice.reviewed_at, invoice.review_note = str(agent_id), now, note or None
    invoice.status = "complete"
    await T.add_note(session, ticket, "work",
                     f"Invoice from {_vendor_text(vendor)} for {po.po_number} marked reviewed by the finance agent."
                     + (f" Note: {note}" if note else ""), author_id=str(agent_id), author_type="person")
    publish(session, "p2p.invoice_reviewed", ticket_number=ticket.ticket_number, po_number=po.po_number,
            vendor_code=vendor.vendor_code, invoice_id=str(invoice.id),
            flags=[f for f in flag_list(invoice.flags) if f not in INFO_FLAGS], note=F.mask_text(note) or None,
            by=str(agent_id))
    log.info("invoice_reviewed", extra={"ticket": ticket.ticket_number})
    await session.flush()
    await _match_after(session, ticket, po, invoice, "invoice_reviewed", settings, now)
    return {"invoice_id": str(invoice.id), "status": "complete", "changed": True}


# ---------------------------------------------------------------- P3.2: set aside, dismiss (assigned agent only)
async def set_aside(session: AsyncSession, agent_id: uuid.UUID, number: str, invoice_id: uuid.UUID, reason: str,
                    *, settings: Settings | None = None) -> dict:
    """A second invoice (no open exception) is set aside with a reason: it stops being red, keeps its number in the
    duplicate index (owner, 29 Nov) and no longer blocks the match, which may run now."""
    settings = settings or get_settings()
    reason = _reason(reason)
    ticket, po, invoice, vendor = await _agent_invoice(session, agent_id, number, invoice_id)
    if not (invoice.flags or {}).get("second_invoice"):
        raise PurchaseError(409, "not_second_invoice", "Only a second invoice for the same purchase order can be set "
                                                       "aside.")
    now = _now()
    invoice.status, invoice.set_aside_by, invoice.set_aside_at, invoice.set_aside_reason = (
        "set_aside", str(agent_id), now, reason)
    invoice.updated_at = now
    await T.add_note(session, ticket, "work", f"Invoice {invoice.invoice_number or '-'} from {_vendor_text(vendor)} "
                                              f"set aside by the finance agent. Reason: {reason}",
                     author_id=str(agent_id), author_type="person")
    publish(session, "p2p.invoice_set_aside", ticket_number=ticket.ticket_number, po_number=po.po_number,
            vendor_code=vendor.vendor_code, invoice_id=str(invoice.id), reason=F.mask_text(reason), by=str(agent_id))
    log.info("invoice_set_aside", extra={"ticket": ticket.ticket_number})
    await session.flush()
    from app.supervisor import match as MATCH
    result = await MATCH.maybe_run(session, ticket, po, trigger="set_aside", settings=settings, now=now)
    return {"invoice_id": str(invoice.id), "status": "set_aside",
            "match": {"passed": result.passed} if result else None}


async def dismiss_email(session: AsyncSession, agent_id: uuid.UUID, number: str, email_id: uuid.UUID,
                        reason: str) -> dict:
    """An invoice email with a wrong PO reference on this ticket is dismissed with a reason (no longer red). It stays
    in the Mail simulator as a record; nothing is attached to a PO."""
    from app.supervisor import finalise as FIN
    from app.tickets import views as V
    reason = _reason(reason)
    ticket = await V.get_ticket(session, number, lock=True)
    FIN._assigned_only(ticket, agent_id)
    email = await session.scalar(select(EmailMessage).where(EmailMessage.id == email_id,
                                                            EmailMessage.ticket_id == ticket.id,
                                                            EmailMessage.kind == KIND).with_for_update()
                                 .execution_options(populate_existing=True))
    if email is None or not (email.flags or {}).get("unknown_po_reference"):
        raise PurchaseError(404, "email_not_found", "No invoice email with a wrong reference on this ticket.")
    if email.dismissed_at is not None:
        return {"email_id": str(email.id), "dismissed": True, "changed": False}
    now = _now()
    email.dismissed_at, email.dismissed_by, email.dismiss_reason = now, str(agent_id), reason
    await T.add_note(session, ticket, "work", f"Invoice email with a wrong reference dismissed by the finance agent. "
                                              f"Reason: {reason}", author_id=str(agent_id), author_type="person")
    publish(session, "p2p.invoice_email_dismissed", ticket_number=ticket.ticket_number, email_id=str(email.id),
            reason=F.mask_text(reason), by=str(agent_id))
    log.info("invoice_email_dismissed", extra={"ticket": ticket.ticket_number})
    await session.flush()
    return {"email_id": str(email.id), "dismissed": True, "changed": True}


async def dismiss_unlinked(session: AsyncSession, agent_id: uuid.UUID, email_id: uuid.UUID, reason: str) -> dict:
    """C1: an inbound email that is linked to NO ticket (e.g. unknown_reference) is dismissed from the Mail simulator
    with a reason. It stays as a record; nothing is attached anywhere. Any finance agent (there is no assigned one)."""
    reason = _reason(reason)
    email = await session.scalar(select(EmailMessage).where(EmailMessage.id == email_id).with_for_update()
                                 .execution_options(populate_existing=True))
    if email is None or email.direction != "in" or email.ticket_id is not None:
        raise PurchaseError(404, "email_not_found", "No received email without a ticket has this id.")
    if email.dismissed_at is not None:
        return {"email_id": str(email.id), "dismissed": True, "changed": False}
    email.dismissed_at, email.dismissed_by, email.dismiss_reason = _now(), str(agent_id), reason
    publish(session, "p2p.invoice_email_dismissed", ticket_number=None, email_id=str(email.id), scope="no_ticket",
            kind=email.kind, reason=F.mask_text(reason), by=str(agent_id))
    log.info("unlinked_email_dismissed", extra={"kind": email.kind})
    await session.flush()
    return {"email_id": str(email.id), "dismissed": True, "changed": True}


# ---------------------------------------------------------------- views (finance agents only)
def _value_text(value) -> str | None:
    return None if value is None else _shown(value)


async def invoice_views(session: AsyncSession, ticket: Ticket) -> list[dict]:
    invoices = (await session.scalars(select(Invoice).where(Invoice.ticket_id == ticket.id)
                                      .order_by(Invoice.created_at))).all()
    out = []
    for inv in invoices:
        lines = (await session.scalars(select(InvoiceLine).where(InvoiceLine.invoice_id == inv.id)
                                       .order_by(InvoiceLine.line_no))).all()
        files = (await session.scalars(select(EmailAttachment).where(EmailAttachment.email_id == inv.email_id)
                                       .order_by(EmailAttachment.created_at))).all()
        email = await session.get(EmailMessage, inv.email_id)
        checks = inv.checks or {}
        flags = flag_list(inv.flags)
        reviewed = inv.reviewed_at is not None
        fields = []
        for name in CHECK.INVOICE_FIELDS:
            c = checks.get(name, {})
            fields.append({"field": name, "label": CHECK.INVOICE_LABELS[name],
                           "value": _value_text(getattr(inv, FIELD_COLUMNS[name])), "source": c.get("source"),
                           "check": c.get("check"), "reason": c.get("reason")})
        if "lines" in checks:
            fields.append({"field": "lines", "label": "Invoice lines", "value": None, **{
                k: checks["lines"].get(k) for k in ("source", "check", "reason")}})
        line_views = []
        for line in lines:
            amount = (CHECK._money(line.quantity * line.unit_price)
                      if line.quantity is not None and line.unit_price is not None else None)
            line_views.append({"line_no": line.line_no, "description": line.description,
                               "quantity": _value_text(line.quantity), "unit_price": _value_text(line.unit_price),
                               "gst_percent": _value_text(line.gst_percent),
                               "amount_excl_gst": _value_text(amount), "checks": line.checks or {}})
        out.append({
            "invoice_id": str(inv.id), "status": inv.status, "first": inv.starts_confirmation,
            "received_at": email.created_at.isoformat() if email and email.created_at else None,
            "model": inv.model, "fields": fields, "lines": line_views, "due_date": _value_text(inv.due_date),
            "payment_days": inv.payment_days,
            "flags": [f for f in flags if f not in INFO_FLAGS],
            "info_flags": [f for f in flags if f in INFO_FLAGS and f != "bank_details_sent"],
            "flag_text": {f: FLAG_TEXT[f] for f in flags if f in FLAG_TEXT},
            "has_bank_details": "bank_details_sent" in flags or bool((email.flags or {}).get("bank_details_sent")),
            "reviewed": reviewed, "reviewed_at": inv.reviewed_at.isoformat() if reviewed else None,
            "review_note": inv.review_note,
            # P3.2: kept as records; a second invoice can be set aside (it blocks the match until then)
            "superseded": inv.status == "superseded", "set_aside": inv.status == "set_aside",
            "set_aside_reason": inv.set_aside_reason,
            "can_set_aside": inv.status not in ("superseded", "set_aside") and "second_invoice" in flags,
            "attachments": [{"id": str(a.id), "file_name": a.file_name, "size_bytes": a.size_bytes, "pages": a.pages,
                             "sha256": a.sha256, "stored": a.stored, "problem": a.problem} for a in files]})
    return out


async def other_emails(session: AsyncSession, ticket: Ticket) -> list[dict]:
    """Delivery emails on this ticket that are not an invoice: an unknown PO reference or a blocked duplicate."""
    saved = select(Invoice.email_id)
    emails = (await session.scalars(select(EmailMessage).where(EmailMessage.ticket_id == ticket.id,
                                                               EmailMessage.kind == KIND,
                                                               EmailMessage.id.not_in(saved))
                                    .order_by(EmailMessage.created_at))).all()
    out = []
    for e in emails:
        flags = flag_list(e.flags)
        if not ({"unknown_po_reference", "duplicate_invoice", "replacement_delivery"} & set(flags)):
            continue                                          # still being read
        vendor = await session.get(Vendor, e.vendor_id) if e.vendor_id else None
        files = (await session.scalars(select(EmailAttachment).where(EmailAttachment.email_id == e.id))).all()
        out.append({"email_id": str(e.id), "received_at": e.created_at.isoformat() if e.created_at else None,
                    "vendor_code": vendor.vendor_code if vendor else None,
                    "kind": ("duplicate" if "duplicate_invoice" in flags else
                             "replacement" if "replacement_delivery" in flags else "unmatched"),
                    "dismissed": e.dismissed_at is not None, "dismiss_reason": e.dismiss_reason,
                    "flags": [f for f in flags if f not in INFO_FLAGS],
                    "flag_text": {f: FLAG_TEXT[f] for f in flags if f in FLAG_TEXT},
                    "attachments": [{"id": str(a.id), "file_name": a.file_name, "size_bytes": a.size_bytes,
                                     "stored": a.stored} for a in files]})
    return out


async def delivery_panel(session: AsyncSession, ticket: Ticket) -> dict | None:
    """The "Delivery and invoice" panel of the finance view. None while nothing has arrived."""
    invoices = await invoice_views(session, ticket)
    others = await other_emails(session, ticket)
    if not invoices and not others:
        return None
    confirmation = await DELIVERY.confirmation_for(session, ticket.id)
    rnd = await DELIVERY.current_round(session, ticket.id)        # P3.2: confirmation rounds
    started = rnd is not None
    due = await session.scalar(select(func.min(Reminder.due_at)).where(
        Reminder.ticket_id == ticket.id, Reminder.status == "due", Reminder.kind.in_(DELIVERY.KINDS)))
    sent = await session.scalar(select(func.count()).select_from(Reminder).where(
        Reminder.ticket_id == ticket.id, Reminder.kind == "delivery_reminder", Reminder.status == "done"))
    alerted = await session.scalar(select(func.count()).select_from(Reminder).where(
        Reminder.ticket_id == ticket.id, Reminder.kind == "delivery_agent_alert", Reminder.status == "done"))
    awaiting = started and confirmation is None and ticket.status not in T.CLOSED
    po_line = await session.scalar(select(PoLine).join(PurchaseOrder, PurchaseOrder.id == PoLine.po_id)
                                   .where(PurchaseOrder.ticket_id == ticket.id, PoLine.line_no == 1))
    return {"invoices": invoices, "other_emails": others, "confirmation": confirmation,
            "round": rnd.round if rnd else None,
            "earlier_confirmations": await DELIVERY.earlier_confirmations(session, ticket.id),
            "awaiting_confirmation": awaiting, "can_record": awaiting,
            "next_reminder": due.isoformat() if due else None, "reminders_sent": sent or 0,
            "agent_alerted": bool(alerted), "unconfirmed_after_alert": awaiting and bool(alerted),
            "quantity_ordered": CHECK.plain(po_line.quantity.normalize()) if po_line else None,
            "unit": po_line.unit if po_line else None}


async def needs_review(session: AsyncSession, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Attention flag invoice_needs_review: an invoice that needs review or has red flags not yet reviewed, or an
    unmatched email that came after the latest saved invoice of the ticket."""
    if not ids:
        return set()
    out, latest = set(), {}
    for ticket_id, status, flags, reviewed_at, created in (await session.execute(
            select(Invoice.ticket_id, Invoice.status, Invoice.flags, Invoice.reviewed_at, Invoice.created_at)
            .where(Invoice.ticket_id.in_(ids)))).all():
        latest[ticket_id] = max(latest.get(ticket_id, created), created)
        if status in ("superseded", "set_aside"):            # P3.2: records only, never red
            continue
        if status == "needs_review" or (reviewed_at is None and any((flags or {}).get(f) for f in NOTICE_FLAGS)):
            out.add(ticket_id)
    for ticket_id, flags, created in (await session.execute(
            select(EmailMessage.ticket_id, EmailMessage.flags, EmailMessage.created_at)
            .where(EmailMessage.ticket_id.in_(ids), EmailMessage.kind == KIND,
                   EmailMessage.dismissed_at.is_(None)))).all():   # P3.2: a dismissed email is no longer red
        if (flags or {}).get("unknown_po_reference") and created > latest.get(ticket_id, created - timedelta(1)):
            out.add(ticket_id)
    return out
