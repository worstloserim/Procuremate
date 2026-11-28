"""Test data for the purchase order (P2.4): complete company details and the company-default penalty terms, written
in the test's rolled-back transaction (the dev database's own values are never changed for real)."""
from decimal import Decimal

from app.masterdata import service as S
from app.models import PenaltyTerms, Setting

COMPANY = {"legal_name": "Test Co Pvt Ltd", "gstin": "27AAACT1234A1Z5",
           "billing_address": "Tower B, 5th floor, Baner Road, Pune 411045",
           "po_number_format": "PO/{FY}/{SEQ:5}",
           "delivery_addresses": [{"label": "Pune office", "address": "Plot 4, Hinjewadi Phase 1, Pune 411057",
                                   "city": "Pune"}]}


async def set_po_company(session, **changes) -> dict:
    value = {**COMPANY, **changes}
    await session.merge(Setting(key="company", value=value))
    await session.flush()
    return value


async def set_default_terms(session, *, per_day="0.50", maximum="10.00", grace=2) -> PenaltyTerms:
    terms = await S.find_penalty_terms(session, None)
    if terms is None:
        terms = PenaltyTerms(vendor_id=None)
        session.add(terms)
    terms.penalty_pct_per_day, terms.max_penalty_pct = Decimal(per_day), Decimal(maximum)
    terms.grace_days, terms.status = grace, "active"
    await session.flush()
    return terms
