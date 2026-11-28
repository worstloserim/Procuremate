"""Mail tool (docs/P2P_DESIGN.md sections 10, 13): sends email through the mail adapter (app/mail/adapter.py).
Plain code, no AI. Reading replies and linking them to tickets by the ticket number in the subject comes in
Phase 2.

send() writes the email and its audit event p2p.email_sent in the CALLER's transaction (rule 10). The event
names recipients by Identity user id only, never by address (no email or address in logs or events).
"""
import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.wiring import get_mail_adapter
from app.events.publisher import publish
from app.masterdata import settings_data as C
from app.models import EmailAttachment, EmailMessage, Ticket, Vendor

log = logging.getLogger("p2p.mail")


def _people(people: list[dict]) -> tuple[list[str], list[uuid.UUID]]:
    """[{user_id, email}] -> (addresses, ids). People without an address are left out."""
    people = [p for p in people if p and p.get("email")]
    return [p["email"] for p in people], [uuid.UUID(str(p["user_id"])) for p in people]


async def send(session: AsyncSession, *, kind: str, to: list[dict], subject: str, body: str,
               cc: list[dict] | None = None, ticket: Ticket | None = None,
               vendor: Vendor | None = None, attachments: list[dict] | None = None) -> EmailMessage:
    """to / cc are Identity people. With vendor= (P2.1, RFQ) the email goes TO that vendor's quote email; the
    vendor is not an Identity user, so the audit event names it by vendor code and the row keeps vendor_id.
    attachments= (P2.4, the PO PDF): files the caller has already put in the file store, as
    {file_name, content_type, size_bytes, sha256, storage_key, pages}. Each becomes an email_attachments row;
    the audit event carries their hashes (section 13), never their content."""
    to_addresses, to_ids = _people(to)
    if vendor is not None:
        to_addresses = [vendor.quote_email] + to_addresses
    cc_addresses, cc_ids = _people(cc or [])
    mailbox = await C.get_value(session, C.MAILBOX)
    message = await get_mail_adapter().send(
        session, kind=kind, to=to_addresses, cc=cc_addresses, subject=subject, body=body,
        from_address=(mailbox or {}).get("address"), ticket_id=ticket.id if ticket else None,
        to_user_ids=to_ids, cc_user_ids=cc_ids, vendor_id=vendor.id if vendor else None)
    for a in attachments or []:
        session.add(EmailAttachment(email_id=message.id, file_name=a["file_name"], content_type=a["content_type"],
                                    size_bytes=a["size_bytes"], sha256=a["sha256"], pages=a.get("pages"),
                                    stored=True, storage_key=a["storage_key"]))
    if attachments:
        await session.flush()
    publish(session, "p2p.email_sent", message_id=message.message_id, kind=kind, mail_mode=message.mail_mode,
            ticket_number=ticket.ticket_number if ticket else None, subject=subject,
            to_user_ids=[str(i) for i in to_ids], cc_user_ids=[str(i) for i in cc_ids],
            **({"vendor_code": vendor.vendor_code} if vendor else {}),
            **({"attachment_sha256": [a["sha256"] for a in attachments]} if attachments else {}))
    log.info("email_sent", extra={"kind": kind, "to_count": len(to_addresses), "cc_count": len(cc_ids)})
    return message
