"""Test helpers for P3.1 (delivery and invoice). The world is test_po_replies.po_world: one PO for 2 units at
Rs 75,000 (Rs 1,50,000 excl. GST, GST 18% = Rs 27,000, Rs 1,77,000 incl. GST), payment terms "30 days after
invoice". Everything is in the test's rolled-back transaction."""
import random
import string
import uuid
from datetime import datetime, timezone

from sqlalchemy import select

from app.agents.invoice_reader import InvoiceReader
from app.filestore.object_store import LocalFolderStore
from app.models import EmailMessage, Invoice, Ticket
from app.settings import get_settings
from app.supervisor import approval as A
from app.supervisor import invoices as INV
from app.supervisor.purchase_order import india_date
from tests.quote_data import FakeChat, now_plus
from tests.test_po_replies import po_world


def new_gstin() -> str:
    """A valid, random GSTIN (vendors.gstin is unique, so tests never clash with dev data)."""
    return ("29" + "".join(random.choices(string.ascii_uppercase, k=5)) + f"{random.randint(0, 9999):04d}" + "F1Z5")


def today():
    return india_date(datetime.now(timezone.utc))


async def invoice_world(session, identity, tmp_path, monkeypatch, *, gstin: str | None = "new"):
    store = LocalFolderStore(tmp_path)
    monkeypatch.setattr(INV, "get_store", lambda: store)
    w = await po_world(session, identity, tmp_path, monkeypatch)
    w.vendor.gstin = new_gstin() if gstin == "new" else gstin
    await session.flush()
    w.store = store
    return w


def invoice_text(w, *, number: str = "INV-0042", unit: int = 75000, extra: str = "") -> str:
    d = today().strftime("%d/%m/%Y")
    return (f"Dear team,\nThe items for purchase order {w.po.po_number} are delivered.\n"
            f"Tax invoice no: {number}\nInvoice date: {d}\nSeller GSTIN: {w.vendor.gstin or '29ZZZZZ0000F1Z5'}\n"
            f"PO number: {w.po.po_number}\nLine 1: Laptop, qty 2, unit price Rs. {unit}, GST 18%\n"
            "Taxable value: Rs. 1,50,000.00\nGST: Rs. 27,000.00\nGrand total: Rs. 1,77,000.00\n"
            f"{extra}Regards, Accounts")


def facts(w, **over) -> dict:
    return {"invoice_number": "INV-0042", "invoice_date": today().isoformat(),
            "vendor_gstin": w.vendor.gstin or "29ZZZZZ0000F1Z5", "po_number": w.po.po_number,
            "delivered_date": None,
            "lines": [{"description": "Laptop", "quantity": 2, "unit_price": 75000, "gst_percent": 18}],
            "taxable_total": "150000.00", "gst_total": "27000.00", "grand_total": "177000.00"} | over


async def send(session, identity, w, text, *, reference=None, from_address=None, pdf=None, user_id=None):
    return await INV.receive_invoice(session, user_id=user_id or w.agent,
                                     reference_text=reference or f"{w.po.po_number} / {w.ticket.ticket_number}",
                                     from_address=from_address or w.vendor.quote_email, text=text, pdf=pdf,
                                     request_id=f"req-{uuid.uuid4()}", identity=identity)


async def read(session, identity, *answers, now=None, settings=None, chat: FakeChat | None = None) -> int:
    chat = chat or FakeChat(*answers)
    reader = InvoiceReader(chat, settings or get_settings())
    return await A.run_due(session, now=now or now_plus(), identity=identity, invoice_reader=reader,
                           settings=settings)


async def invoices_of(session, w) -> list[Invoice]:
    return list((await session.scalars(select(Invoice).where(Invoice.po_id == w.po.id)
                                       .order_by(Invoice.created_at)
                                       .execution_options(populate_existing=True))).all())


async def email_of(session, result) -> EmailMessage:
    return await session.scalar(select(EmailMessage).where(EmailMessage.id == uuid.UUID(result["email_id"]))
                                .execution_options(populate_existing=True))


async def ticket_of(session, w) -> Ticket:
    return await session.scalar(select(Ticket).where(Ticket.id == w.ticket.id)
                                .execution_options(populate_existing=True))


async def delivered(session, identity, w, **over):
    """The vendor's delivery + invoice email, read by the worker: the first invoice is saved."""
    result = await send(session, identity, w, invoice_text(w))
    await read(session, identity, facts(w, **over))
    return result
