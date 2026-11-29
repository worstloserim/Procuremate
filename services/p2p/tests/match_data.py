"""Test helpers for P3.2 (three-way match). The world is invoice_data.invoice_world: one PO for 2 units at Rs 75,000,
GST 18% (Rs 1,77,000 incl. GST). Everything is in the test's rolled-back transaction."""
from decimal import Decimal

from sqlalchemy import select

from app.models import ExceptionCase, MatchResult, Ticket, TicketLink
from app.supervisor import delivery as D
from tests.invoice_data import facts, read, send, today


def money(value: Decimal) -> str:
    return f"{value:.2f}"


def text_for(w, *, number: str = "INV-0042", qty: int = 2, unit: int = 75000, gst: int = 18) -> str:
    """A vendor email whose numbers agree with each other (so the P3.1 invoice checks pass)."""
    taxable = Decimal(qty * unit)
    tax = taxable * gst / 100
    d = today().strftime("%d/%m/%Y")
    return (f"Dear team,\nThe items for purchase order {w.po.po_number} are delivered.\n"
            f"Tax invoice no: {number}\nInvoice date: {d}\nSeller GSTIN: {w.vendor.gstin}\n"
            f"PO number: {w.po.po_number}\nLine 1: Laptop, qty {qty}, unit price Rs. {unit}, GST {gst}%\n"
            f"Taxable value: Rs. {money(taxable)}\nGST: Rs. {money(tax)}\nGrand total: Rs. {money(taxable + tax)}\n"
            "Regards, Accounts")


def facts_for(w, *, number: str = "INV-0042", qty: int = 2, unit: int = 75000, gst: int = 18) -> dict:
    taxable = Decimal(qty * unit)
    tax = taxable * gst / 100
    return facts(w, invoice_number=number,
                 lines=[{"description": "Laptop", "quantity": qty, "unit_price": unit, "gst_percent": gst}],
                 taxable_total=money(taxable), gst_total=money(tax), grand_total=money(taxable + tax))


async def invoice(session, identity, w, **values):
    """The vendor's delivery + invoice email, read by the worker."""
    result = await send(session, identity, w, text_for(w, **values))
    await read(session, identity, facts_for(w, **values))
    return result


async def confirm(session, identity, w, outcome: str = "received_ok", **extra):
    body = {"outcome": outcome, **extra}
    if outcome != "received_ok":
        body.setdefault("description", "seen at the desk")
    return await D.confirm(session, identity, w.employee, w.ticket.ticket_number, body)


async def results(session, w) -> list[MatchResult]:
    return list((await session.scalars(select(MatchResult).where(MatchResult.ticket_id == w.ticket.id)
                                       .order_by(MatchResult.created_at)
                                       .execution_options(populate_existing=True))).all())


async def cases(session, w) -> list[ExceptionCase]:
    return list((await session.scalars(select(ExceptionCase).where(ExceptionCase.rt_ticket_id == w.ticket.id)
                                       .order_by(ExceptionCase.created_at)
                                       .execution_options(populate_existing=True))).all())


async def child(session, parent: Ticket, link_type: str) -> Ticket | None:
    return await session.scalar(select(Ticket).join(TicketLink, TicketLink.child_ticket_id == Ticket.id)
                                .where(TicketLink.parent_ticket_id == parent.id, TicketLink.link_type == link_type)
                                .execution_options(populate_existing=True))


async def fresh(session, ticket: Ticket) -> Ticket:
    return await session.scalar(select(Ticket).where(Ticket.id == ticket.id).execution_options(populate_existing=True))
