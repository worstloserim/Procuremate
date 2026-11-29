"""Check tool (docs/P2P_DESIGN.md sections 4, 9, 10): fixed rules only, same answer every time.

P1.4:
  estimate()     stage 1: latest prices of ACTIVE vendors mapped to the item (active mapping too) x quantity.
                 The estimate is the HIGHEST price x quantity, and the range low-high is shown too
                 (owner decision Q1, 24 Nov). Prices exclude GST.
  check_codes()  stage 2: project exists and is active, task exists and is active under it, and the project
                 owner is an active partner (re-checked in Identity, fail closed). The owner is the approver
                 (owner correction, 24 Nov: NOT the requester's reporting partner).
  check_budget() stage 3: available = amount - spent - committed must cover the estimate.
P2.2:
  check_quote()  stage 6: the plain-code checks after the model reads a vendor reply (see the function).
P2.3:
  recommend()    stage 7: the best usable quote by a fixed rule; needs_reapproval(): the 10% rule.
P3.1:
  check_invoice() stage 9: evidence, GST rates, sums within Rs 1, PO number, invoice date, GSTIN; payment_days()
                  reads the PO terms; normalise_ref() is the form used for duplicate invoice numbers.
P3.2:
  three_way_match() stage 10: PO / invoice / received, exact quantity, unit price and GST, grand total within Rs 1
                    (MATCH_TOTAL_TOLERANCE_INR); difference_text() puts one difference in words.
P4.1:
  payable()       stages 11-12: gross, late penalty on the invoice taxable value (capped, to the rupee), waivers,
                  deductions, net (never below 0); days_late(), utr_ok(), vendor_rating() (D2 formula).
"""
import logging
import re
from dataclasses import dataclass
from datetime import timedelta
from decimal import ROUND_CEILING, ROUND_HALF_UP, Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.masterdata import service as S
from app.models import Budget, Item, Project, Task, Vendor, VendorItem

log = logging.getLogger("p2p.check")
CENT = Decimal("0.01")


# ---------------------------------------------------------------- stage 1: estimate
@dataclass(frozen=True)
class Estimate:
    no_vendor: bool
    total: Decimal | None        # highest price x quantity (the estimate)
    low: Decimal | None          # lowest price x quantity
    unit_high: Decimal | None
    unit_low: Decimal | None
    vendors: list[dict]          # [{vendor_code, price, price_updated_at, lead_time_days}], highest price first
    lead_min: int | None
    lead_max: int | None


async def active_prices(session: AsyncSession, item: Item) -> list[dict]:
    rows = await session.execute(
        select(VendorItem, Vendor).join(Vendor, Vendor.id == VendorItem.vendor_id)
        .where(VendorItem.item_id == item.id, VendorItem.status == "active", Vendor.status == "active")
        .order_by(VendorItem.latest_price.desc(), Vendor.vendor_code))
    return [{"vendor_code": v.vendor_code, "price": m.latest_price, "lead_time_days": m.lead_time_days,
             "price_updated_at": m.price_updated_at.isoformat() if m.price_updated_at else None}
            for m, v in rows.all()]


def _money(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


async def estimate(session: AsyncSession, item: Item, quantity: Decimal) -> Estimate:
    """An inactive item never reaches here (the caller refuses it first)."""
    vendors = await active_prices(session, item)
    if not vendors:
        return Estimate(True, None, None, None, None, [], None, None)
    high, low = vendors[0]["price"], vendors[-1]["price"]
    leads = [v["lead_time_days"] for v in vendors if v["lead_time_days"] is not None]
    return Estimate(False, _money(high * quantity), _money(low * quantity), high, low, vendors,
                    min(leads) if leads else None, max(leads) if leads else None)


# ---------------------------------------------------------------- stage 2: project and task codes
@dataclass(frozen=True)
class CodeProblem:
    which: str       # project | task
    reason: str      # not_found | closed | owner_not_partner
    message: str


@dataclass(frozen=True)
class CodesOk:
    project: Project
    task: Task
    owner: dict      # Identity hierarchy answer of the project owner (the approving partner)


async def check_codes(session: AsyncSession, identity: IdentityClient, project_code: str,
                      task_code: str) -> CodesOk | CodeProblem:
    """Says exactly which code is wrong (section 4 stage 2). IdentityUnavailable is NOT caught (fail closed)."""
    project_code, task_code = (project_code or "").strip().upper(), (task_code or "").strip().upper()
    project = await S.find_project(session, project_code) if project_code else None
    if project is None:
        return CodeProblem("project", "not_found", f"Project code {project_code or '(empty)'} does not exist. "
                                                   "Please check the project code.")
    if project.status != "active":
        return CodeProblem("project", "closed", f"Project {project.project_code} is closed. "
                                                "Please use an active project code.")
    task = await S.find_task(session, project.id, task_code) if task_code else None
    if task is None:
        return CodeProblem("task", "not_found", f"Task code {task_code or '(empty)'} does not exist under project "
                                                f"{project.project_code}. Please check the task code.")
    if task.status != "active":
        return CodeProblem("task", "closed", f"Task {task.task_code} under project {project.project_code} is "
                                             "closed. Please use an active task code.")
    owner = await identity.hierarchy(project.partner_user_id)
    if owner is None or not owner.get("is_active") or not owner.get("is_partner"):
        # CLAUDE.md open item: the owner lost the partner role. Finance support / data admin fixes the owner.
        return CodeProblem("project", "owner_not_partner",
                           f"The owner of project {project.project_code} is no longer an active partner, so nobody "
                           "can approve it. Please contact finance support or the data admin.")
    return CodesOk(project, task, owner)


# ---------------------------------------------------------------- stage 3: budget
@dataclass(frozen=True)
class BudgetResult:
    ok: bool
    available: Decimal
    shortfall: Decimal       # 0 when ok


async def check_budget(session: AsyncSession, project: Project, amount: Decimal) -> BudgetResult:
    """available = budget - spent - committed (section 3). The budget row is locked until commit, so a
    payment or PO (later batches) cannot change it between this check and the save."""
    budget: Budget | None = await S.get_budget(session, project.id, lock=True)
    available = (budget.amount - budget.spent - budget.committed) if budget else Decimal("0.00")
    shortfall = max(amount - available, Decimal("0.00"))
    return BudgetResult(shortfall == 0, available, shortfall)


# ---------------------------------------------------------------- stage 6: quote checks (P2.2)
QUOTE_FIELDS = ("unit_price", "gst_percent", "total", "delivery_days", "validity_days", "payment_terms", "currency")
REQUIRED_FIELDS = ("unit_price", "gst_percent", "total", "delivery_days", "validity_days", "payment_terms")
NUMBER_FIELDS = ("unit_price", "gst_percent", "total", "delivery_days", "validity_days")
FIELD_LABELS = {"unit_price": "Unit price (excluding GST)", "gst_percent": "GST %",
                "total": "Total amount (including GST)", "delivery_days": "Delivery time (days after the PO)",
                "validity_days": "Quote validity (days)", "payment_terms": "Payment terms", "currency": "Currency"}
OK, REVIEW, MISSING = "ok", "needs_review", "missing"
NOT_IN_TEXT = "this number is not in the vendor's text"   # A4 evidence check; such values are asked to confirm
# A number that does not start inside a word: "V5A2" and "RT0000012" are codes, not amounts. "Rs80000" and
# "INR80000" are amounts, so those prefixes are removed first.
_NUMBER_RE = re.compile(r"(?<![A-Za-z\d])\d[\d,]*(?:\.\d+)?")
_MONEY_PREFIX_RE = re.compile(r"(?i)\b(?:rs|inr)\.?(?=\d)")


@dataclass(frozen=True)
class FieldCheck:
    value: str | None
    source: str          # model | default (agent corrections are written by the supervisor)
    check: str           # ok | needs_review | missing
    reason: str | None = None


def numbers_in(text: str) -> set[Decimal]:
    """Every number written in the vendor's text: '1,77,000' -> 177000, '18%' -> 18 (A4 evidence check)."""
    found = set()
    for raw in _NUMBER_RE.findall(_MONEY_PREFIX_RE.sub(" ", text or "")):
        digits = raw.replace(",", "").rstrip(".")
        if digits:
            found.add(Decimal(digits))
    return found


def plain(value: Decimal) -> str:
    """Decimal as plain text without exponent: 177000.00 -> '177000.00', 18 -> '18'."""
    return format(value, "f")


def check_quote(facts: dict, *, quantity: Decimal, source_text: str, gst_rates: set[Decimal],
                tolerance_pct: Decimal, tolerance_inr: Decimal, validity_default_days: int) -> dict[str, FieldCheck]:
    """Fixed rules after the model (owner decisions 27 Nov). A failed check marks the field needs_review; a value
    is never fixed silently.
    - A4: a number is ok only if it appears in the vendor's text.
    - numbers must be positive (GST and delivery days may be 0).
    - B4: GST must be in GST_ALLOWED_RATES; total = unit price x quantity x (1 + GST/100) within 1% or Rs 500,
      whichever is lower.
    - the vendor must quote our quantity; currency INR (not stated: INR, source default).
    - A1: validity not stated -> QUOTE_VALIDITY_DEFAULT_DAYS (15), source default."""
    seen = numbers_in(source_text)
    out: dict[str, FieldCheck] = {}
    for name in NUMBER_FIELDS:
        value = facts.get(name)
        if value is None:
            if name == "validity_days":
                out[name] = FieldCheck(str(validity_default_days), "default", OK,
                                       f"not stated; {validity_default_days} days by default")
            else:
                out[name] = FieldCheck(None, "model", MISSING)
            continue
        value = Decimal(str(value))
        zero_ok = name in ("gst_percent", "delivery_days")
        if value < 0 or (value == 0 and not zero_ok):
            out[name] = FieldCheck(plain(value), "model", REVIEW, "must be more than 0")
        elif value not in seen:
            out[name] = FieldCheck(plain(value), "model", REVIEW, NOT_IN_TEXT)
        else:
            out[name] = FieldCheck(plain(value), "model", OK)

    gst = out["gst_percent"]
    if gst.check == OK and Decimal(gst.value) not in gst_rates:
        rates = ", ".join(plain(r) for r in sorted(gst_rates))
        out["gst_percent"] = FieldCheck(gst.value, "model", REVIEW, f"GST {gst.value}% is not an allowed rate ({rates})")

    quoted_qty = facts.get("quantity")
    unit = out["unit_price"]
    if unit.value is not None and quoted_qty is not None and Decimal(str(quoted_qty)) != quantity:
        out["unit_price"] = FieldCheck(unit.value, "model", REVIEW,
                                       f"the vendor quoted for {plain(Decimal(str(quoted_qty)))}, "
                                       f"the request is for {plain(quantity.normalize())}")

    total = out["total"]
    if all(out[f].value is not None for f in ("unit_price", "gst_percent", "total")):
        expected = _money(Decimal(out["unit_price"].value) * quantity * (1 + Decimal(out["gst_percent"].value) / 100))
        allowed = min(expected * tolerance_pct / 100, tolerance_inr)
        if abs(Decimal(total.value) - expected) > allowed and total.check != REVIEW:
            out["total"] = FieldCheck(total.value, "model", REVIEW,
                                      f"unit price x quantity x (1 + GST) is {inr(expected)}")

    terms = (facts.get("payment_terms") or "").strip()
    out["payment_terms"] = FieldCheck(terms[:200], "model", OK) if terms else FieldCheck(None, "model", MISSING)

    currency = (facts.get("currency") or "").strip().upper()
    if not currency:
        out["currency"] = FieldCheck("INR", "default", OK, "not stated; INR by default")
    elif currency != "INR":
        out["currency"] = FieldCheck(currency[:3], "model", REVIEW, "only INR quotes can be compared")
    else:
        out["currency"] = FieldCheck("INR", "model", OK)
    return out


def missing_fields(checks: dict[str, FieldCheck]) -> list[str]:
    return [f for f in REQUIRED_FIELDS if checks[f].check == MISSING]


def unconfirmed_fields(checks: dict[str, FieldCheck]) -> list[str]:
    """Values the vendor never wrote (A4 failed, e.g. a total the model calculated): the vendor is asked to confirm
    them in the same email as the missing fields (owner fix 1 after the P2.2 manual test)."""
    return [f for f in NUMBER_FIELDS if checks[f].check == REVIEW and checks[f].reason == NOT_IN_TEXT]


# ---------------------------------------------------------------- stage 7: recommendation and the 10% rule (P2.3)
@dataclass(frozen=True)
class Recommendation:
    pick: dict | None             # the recommended candidate, None when nothing is usable
    meets_need_by: bool | None
    rule: str | None              # the one-line reason
    ranked: list[dict]            # every usable candidate, best first


def _date_text(d) -> str:
    return d.strftime("%d %b %Y")


def recommend(candidates: list[dict], *, need_by, today) -> Recommendation:
    """Plain rule (owner decision Q1, 28 Nov), no AI: among the usable quotes, the lowest amount EXCLUDING GST
    (unit price x quantity, the same basis as the estimate, the budget and the 10% rule) among those that can
    deliver by the need-by date (today + delivery days <= need-by). If none can, the lowest amount overall and the
    flag. Ties: shorter delivery, then longer validity, then vendor code.
    candidate: {quote_id, vendor_code, amount_excl_gst, delivery_days, validity_days, ...}."""
    def key(c):
        return (Decimal(c["amount_excl_gst"]), int(c["delivery_days"]), -int(c["validity_days"]), c["vendor_code"])

    ranked = sorted(candidates, key=key)
    if not ranked:
        return Recommendation(None, None, None, [])
    in_time = [c for c in ranked if (today + timedelta(days=int(c["delivery_days"]))) <= need_by]
    if in_time:
        pick = in_time[0]
        rule = (f"Lowest amount {inr(Decimal(pick['amount_excl_gst']))} excl. GST of {len(in_time)} usable "
                f"quote{'s' if len(in_time) != 1 else ''} that can deliver by {_date_text(need_by)}.")
        return Recommendation(pick, True, rule, ranked)
    pick = ranked[0]
    rule = (f"No usable quote can deliver by {_date_text(need_by)}; lowest amount "
            f"{inr(Decimal(pick['amount_excl_gst']))} excl. GST of {len(ranked)} usable "
            f"quote{'s' if len(ranked) != 1 else ''}.")
    return Recommendation(pick, False, rule, ranked)


def increase_pct(amount: Decimal, approved: Decimal, *, round_up: bool = False) -> Decimal:
    """(amount - approved) / approved in percent, 2 decimals, for display only (the 10% rule uses exact values).
    P2.3a (owner 28 Nov): when round 2 is needed (round_up=True) the shown value rounds UP, so it never reads as
    equal to the limit: 10.00125% -> 10.01%. Otherwise half-up (exactly 10% stays 10.00)."""
    if not approved:
        return Decimal("0.00")
    rounding = ROUND_CEILING if round_up else ROUND_HALF_UP
    return ((amount - approved) * 100 / approved).quantize(CENT, rounding=rounding)


def change_text(pct) -> str:
    """P2.5a (owner 28 Nov): the stored signed % in words, the same everywhere (Finalise box, Approvals tab,
    round-2 email): -1.25 -> "1.25% below the approved amount", 10.01 -> "10.01% above the approved amount"."""
    value = Decimal(str(pct)).quantize(CENT)
    if value == 0:
        return "same as the approved amount"
    return f"{abs(value)}% {'below' if value < 0 else 'above'} the approved amount"


def needs_reapproval(amount: Decimal, approved: Decimal, pct: Decimal) -> bool:
    """Section 4 stage 7 / 14: more than 10% above the approved amount (both excl. GST). Exactly 10% is fine."""
    return amount > approved * (1 + pct / 100)


# ---------------------------------------------------------------- stage 8: dates in a vendor's PO reply (P2.5)
_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"), start=1)}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_ISO_RE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
_NUMERIC_RE = re.compile(r"(?<![\d/.-])(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?(?![\d/-]|\.\d|\s*%)")
_DAY_MON_RE = re.compile(rf"\b(\d{{1,2}})(?!\d)(?:st|nd|rd|th)?\s+(?:of\s+)?{_MON}(?:,?\s+(\d{{4}})(?!\d))?",
                         re.IGNORECASE)
_MON_DAY_RE = re.compile(rf"\b{_MON}\s+(\d{{1,2}})(?!\d)(?:st|nd|rd|th)?(?:,?\s+(\d{{4}})(?!\d))?", re.IGNORECASE)


def _make_date(day: int, month: int, year: int | None, on_or_after):
    """A real date; without a year, the next such date on or after the PO date (owner decision Q6)."""
    from datetime import date as _date
    try:
        if year is not None:
            return _date(year + 2000 if year < 100 else year, month, day)
        candidate = _date(on_or_after.year, month, day)
        return candidate if candidate >= on_or_after else _date(on_or_after.year + 1, month, day)
    except ValueError:
        return None


def dates_in(text: str, on_or_after) -> set:
    """Every calendar date WRITTEN in the vendor's text (owner decision Q6, 28 Nov): 2026-12-05, 05/12/2026,
    05-12-26, 5.12.2026, 05/12 (read the Indian way: day first), 5 Dec 2026, 5th of December, Dec 5, 2026.
    "within 7 days" is not a date. A date without a year is the next such date on or after the PO date."""
    found, text = set(), text or ""
    for y, m, d in _ISO_RE.findall(text):
        found.add(_make_date(int(d), int(m), int(y), on_or_after))
    for d, m, y in _NUMERIC_RE.findall(_ISO_RE.sub(" ", text)):
        found.add(_make_date(int(d), int(m), int(y) if y else None, on_or_after))
    for d, mon, y in _DAY_MON_RE.findall(text):
        found.add(_make_date(int(d), _MONTHS[mon[:3].lower()], int(y) if y else None, on_or_after))
    for mon, d, y in _MON_DAY_RE.findall(text):
        found.add(_make_date(int(d), _MONTHS[mon[:3].lower()], int(y) if y else None, on_or_after))
    found.discard(None)
    return found


def check_po_date(value, *, source_text: str, po_date, deliver_by) -> tuple[str, str | None]:
    """(outcome, reason) for the date the model read from a PO reply. outcome: confirmed (on or before Deliver
    by) | later | no_date. The date must be written in the vendor's text (evidence) and not before the PO date."""
    if value is None:
        return "no_date", "the reply gives no delivery date"
    if value not in dates_in(source_text, po_date):
        return "no_date", "this date is not written in the vendor's reply"
    if value < po_date:
        return "no_date", "the date is before the purchase order date"
    return ("confirmed", None) if value <= deliver_by else ("later", None)


# ---------------------------------------------------------------- stage 9: invoice checks (P3.1)
INVOICE_FIELDS = ("invoice_number", "invoice_date", "vendor_gstin", "po_number", "delivered_date", "taxable_total",
                  "gst_total", "grand_total", "payment_days")
INVOICE_REQUIRED = ("invoice_number", "invoice_date", "vendor_gstin", "po_number", "taxable_total", "gst_total",
                    "grand_total", "payment_days")
LINE_FIELDS = ("description", "quantity", "unit_price", "gst_percent")
INVOICE_LABELS = {"invoice_number": "Invoice number", "invoice_date": "Invoice date", "vendor_gstin": "Vendor GSTIN",
                  "po_number": "PO number on the invoice", "delivered_date": "Delivered on",
                  "taxable_total": "Taxable total (excl. GST)", "gst_total": "GST total",
                  "grand_total": "Grand total (incl. GST)", "payment_days": "Payment days (from the PO terms)",
                  "description": "Item", "quantity": "Quantity", "unit_price": "Unit price (excl. GST)",
                  "gst_percent": "GST %"}
NOT_WRITTEN = "this value is not in the vendor's text"
_GSTIN_RE = re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_NORM_RE = re.compile(r"[\s\-/_.]+")


def normalise_ref(value: str | None) -> str | None:
    """'INV/2026-27/0042 ' -> 'INV2026270042'. Invoice and PO numbers are compared in this form (duplicates too)."""
    if value is None:
        return None
    norm = _NORM_RE.sub("", str(value)).upper()
    return norm or None


def payment_days(terms: str | None) -> int | None:
    """Days after the invoice from the PO payment terms (owner decision Q3, 28 Nov): "30 days after invoice" -> 30,
    "Net 45" -> 45, "within 15 days" -> 15, "advance" / "immediate" / "on delivery" -> 0. Anything else (two numbers,
    a % split, no number) -> None: the invoice needs review and the agent enters the days."""
    text = (terms or "").lower()
    if not text.strip() or "%" in text:
        return None
    days = {int(d) for d in re.findall(r"\b(\d{1,3})\s*(?:days?|d)\b", text)}
    days |= {int(d) for d in re.findall(r"\bnet\s*-?\s*(\d{1,3})\b", text)}
    now_words = re.search(r"\b(advance|immediate(?:ly)?|on delivery|against delivery|cash on delivery|cod)\b", text)
    if len(days) == 1 and not now_words:
        value = days.pop()
        return value if value <= 365 else None
    if not days and now_words:
        return 0
    return None


def _num(value) -> Decimal | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        return None


def check_invoice(header: dict, lines: list[dict], *, agent_set: set[str], source_text: str, po_number: str,
                  po_date, today, master_gstin: str | None, gst_rates: set[Decimal],
                  tolerance_inr: Decimal) -> tuple[dict[str, FieldCheck], list[dict[str, FieldCheck]], dict]:
    """Plain-code checks of one invoice (Batch P3.1, owner decisions 28 Nov). Returns (header checks, line checks,
    info flags). A failed check marks the value needs_review; nothing is fixed silently.
    - Evidence: a value the model read must be written in the vendor's text (numbers, the invoice and PO numbers,
      dates). Values the agent set (agent_set: "invoice_number", "line:1:quantity") skip only this rule.
    - GST rate of every line in GST_ALLOWED_RATES (0, 5, 18, 40).
    - Sum of the lines = taxable total, sum of line GST = GST total, taxable + GST = grand total, each within
      INVOICE_SUM_TOLERANCE_INR (Rs 1).
    - The invoice's PO number = the linked PO (normalised).
    - Q6: the invoice date is not after today and not before the PO date; the GSTIN must equal the vendor's GSTIN in
      master data (no GSTIN on record: only the info flag vendor_gstin_not_on_record).
    - payment_days comes from the PO terms (payment_days()); not readable -> needs_review."""
    seen_numbers = numbers_in(source_text)
    seen_text = normalise_ref(source_text) or ""
    seen_dates = dates_in(source_text, po_date)
    info: dict = {}

    def src(key: str) -> str:
        return "agent" if key in agent_set else "model"

    def ok(key, value):
        return FieldCheck(value, src(key), OK)

    def review(key, value, reason):
        return FieldCheck(value, src(key), REVIEW, reason)

    def missing(key):
        return FieldCheck(None, src(key), MISSING)

    def written_number(key, value: Decimal) -> bool:
        return key in agent_set or value in seen_numbers

    out: dict[str, FieldCheck] = {}
    # text fields
    for key in ("invoice_number", "po_number"):
        value = (header.get(key) or "").strip() or None
        if value is None:
            out[key] = missing(key)
        elif key not in agent_set and normalise_ref(value) not in seen_text:
            out[key] = review(key, value, NOT_WRITTEN)
        else:
            out[key] = ok(key, value)
    po = out["po_number"]
    if po.value is not None and po.check == OK and normalise_ref(po.value) != normalise_ref(po_number):
        out["po_number"] = review("po_number", po.value, f"the invoice names {po.value}; this is {po_number}")

    gstin = (header.get("vendor_gstin") or "").strip().upper() or None
    if gstin is None:
        out["vendor_gstin"] = missing("vendor_gstin")
    elif not _GSTIN_RE.match(gstin):
        out["vendor_gstin"] = review("vendor_gstin", gstin, "not a valid GSTIN")
    elif "vendor_gstin" not in agent_set and gstin not in seen_text:
        out["vendor_gstin"] = review("vendor_gstin", gstin, NOT_WRITTEN)
    elif master_gstin and gstin != master_gstin.strip().upper():
        out["vendor_gstin"] = review("vendor_gstin", gstin, "does not match the vendor's GSTIN in master data")
    else:
        out["vendor_gstin"] = ok("vendor_gstin", gstin)
        if not master_gstin:
            info["vendor_gstin_not_on_record"] = True

    # dates
    for key in ("invoice_date", "delivered_date"):
        value = header.get(key)
        if value is None:
            out[key] = missing(key) if key == "invoice_date" else FieldCheck(None, src(key), OK, "not stated")
            continue
        shown = value.isoformat()
        if key not in agent_set and value not in seen_dates:
            out[key] = review(key, shown, NOT_WRITTEN)
        elif value < po_date:
            out[key] = review(key, shown, "before the purchase order date")
        elif value > today:
            out[key] = review(key, shown, "after today")
        else:
            out[key] = ok(key, shown)

    # totals
    for key in ("taxable_total", "gst_total", "grand_total"):
        value = _num(header.get(key))
        if value is None:
            out[key] = missing(key)
        elif value < 0 or (value == 0 and key != "gst_total"):
            out[key] = review(key, plain(value), "must be more than 0")
        elif not written_number(key, value):
            out[key] = review(key, plain(value), NOT_WRITTEN)
        else:
            out[key] = ok(key, plain(value))

    # payment days (from the PO, or the agent)
    days = header.get("payment_days")
    out["payment_days"] = (FieldCheck(str(days), "agent" if "payment_days" in agent_set else "po", OK)
                           if days is not None else
                           FieldCheck(None, "po", REVIEW, "the PO payment terms do not give a number of days"))

    # lines
    line_checks: list[dict[str, FieldCheck]] = []
    taxable_sum, gst_sum, complete_lines = Decimal("0"), Decimal("0"), bool(lines)
    rates = ", ".join(plain(r) for r in sorted(gst_rates))
    for i, line in enumerate(lines, start=1):
        c: dict[str, FieldCheck] = {}
        k = lambda name: f"line:{i}:{name}"   # noqa: E731
        desc = (line.get("description") or "").strip() or None
        c["description"] = FieldCheck(desc[:200] if desc else None, src(k("description")), OK if desc else MISSING)
        for name in ("quantity", "unit_price", "gst_percent"):
            value = _num(line.get(name))
            if value is None:
                c[name] = FieldCheck(None, src(k(name)), MISSING)
            elif value < 0 or (value == 0 and name != "gst_percent"):
                c[name] = FieldCheck(plain(value), src(k(name)), REVIEW, "must be more than 0")
            elif k(name) not in agent_set and value not in seen_numbers:
                c[name] = FieldCheck(plain(value), src(k(name)), REVIEW, NOT_WRITTEN)
            elif name == "gst_percent" and value not in gst_rates:
                c[name] = FieldCheck(plain(value), src(k(name)), REVIEW,
                                     f"GST {plain(value)}% is not an allowed rate ({rates})")
            else:
                c[name] = FieldCheck(plain(value), src(k(name)), OK)
        values = [_num(c[n].value) for n in ("quantity", "unit_price", "gst_percent")]
        if any(v is None for v in values):
            complete_lines = False
        else:
            qty, unit, gst = values
            amount = _money(qty * unit)
            taxable_sum += amount
            gst_sum += _money(amount * gst / 100)
        line_checks.append(c)

    if not lines:
        out["lines"] = FieldCheck(None, "model", MISSING, "no invoice lines were read")
    if complete_lines:
        for key, expected, what in (("taxable_total", taxable_sum, "the sum of the lines"),
                                    ("gst_total", gst_sum, "the sum of the line GST")):
            got = _num(out[key].value)
            if got is not None and out[key].check == OK and abs(got - expected) > tolerance_inr:
                out[key] = review(key, out[key].value, f"{what} is {inr(expected)}")
    taxable, gst_total, grand = (_num(out[n].value) for n in ("taxable_total", "gst_total", "grand_total"))
    if None not in (taxable, gst_total, grand) and out["grand_total"].check == OK \
            and abs(taxable + gst_total - grand) > tolerance_inr:
        out["grand_total"] = review("grand_total", out["grand_total"].value,
                                    f"taxable total + GST total is {inr(taxable + gst_total)}")
    return out, line_checks, info


def invoice_ok(header: dict[str, FieldCheck], lines: list[dict[str, FieldCheck]]) -> bool:
    """Every required value present and every check ok (delivered_date is optional)."""
    if any(c.check != OK for c in header.values()):
        return False
    return all(c.check == OK for line in lines for c in line.values())


# ---------------------------------------------------------------- stage 10: three-way match (P3.2)
MATCH_LABELS = {"quantity": "Quantity", "quantity_received": "Quantity received", "unit_price": "Unit price (excl. GST)",
                "gst_percent": "GST %", "grand_total": "Grand total (incl. GST)", "condition": "Condition",
                "line_missing": "Line missing on the invoice", "line_not_on_po": "Invoice line not on the PO"}
MONEY_FIELDS = ("unit_price", "grand_total")
BAD_CONDITIONS = ("damaged", "wrong_item")


def _text(value) -> str | None:
    if value is None:
        return None
    return plain(value.normalize()) if isinstance(value, Decimal) and value == value.to_integral() else (
        plain(value) if isinstance(value, Decimal) else str(value))


def _diff(line_no, field, po=None, invoice=None, received=None) -> dict:
    return {"line_no": line_no, "field": field, "po": _text(po), "invoice": _text(invoice),
            "received": _text(received)}


def expected_total(po_lines: list, received: dict[int, Decimal], basis: str) -> Decimal:
    """The grand total the invoice must show: the PO total, or (basis received_qty, after the agent closed the
    undelivered quantity) unit price x quantity received x (1 + GST) per line."""
    total = Decimal("0")
    for line in po_lines:
        if basis == "received_qty":
            amount = _money(line.unit_price * received.get(line.line_no, Decimal("0")))
            total += amount + _money(amount * line.gst_percent / 100)
        else:
            total += line.total_incl_gst
    return _money(total)


def three_way_match(po_lines: list, invoice_lines: list, delivery_lines: list, *, grand_total: Decimal | None,
                    tolerance: Decimal, basis: str = "po_qty") -> tuple[bool, list[dict]]:
    """PO / invoice / received (owner decisions 28 Nov). Every invoice line maps to a PO line (by line number);
    quantity, unit price excl. GST and GST % must be EXACTLY the PO line's; the invoice quantity must equal the
    quantity received; a damaged or wrong item is a difference; the grand total must equal the PO total within
    `tolerance` rupees. basis received_qty: the expected quantity is the quantity received (the agent closed the
    undelivered rest). Returns (passed, differences); every difference names field, PO, invoice and received."""
    diffs: list[dict] = []
    by_no = {l.line_no: l for l in invoice_lines}
    got = {d.line_no: d for d in delivery_lines}
    received = {n: d.quantity_received for n, d in got.items()}
    for line in po_lines:
        inv = by_no.get(line.line_no)
        recv = got.get(line.line_no)
        recv_qty = recv.quantity_received if recv else None
        if inv is None:
            diffs.append(_diff(line.line_no, "line_missing", po=line.quantity, received=recv_qty))
            continue
        expected_qty = recv_qty if basis == "received_qty" and recv_qty is not None else line.quantity
        if inv.quantity is None or inv.quantity != expected_qty:
            diffs.append(_diff(line.line_no, "quantity", po=line.quantity, invoice=inv.quantity, received=recv_qty))
        if recv_qty is not None and inv.quantity is not None and inv.quantity != recv_qty and \
                inv.quantity == expected_qty:
            diffs.append(_diff(line.line_no, "quantity_received", po=line.quantity, invoice=inv.quantity,
                               received=recv_qty))
        if inv.unit_price is None or inv.unit_price != line.unit_price:
            diffs.append(_diff(line.line_no, "unit_price", po=line.unit_price, invoice=inv.unit_price))
        if inv.gst_percent is None or inv.gst_percent != line.gst_percent:
            diffs.append(_diff(line.line_no, "gst_percent", po=line.gst_percent, invoice=inv.gst_percent))
        if recv is not None and recv.condition in BAD_CONDITIONS:
            diffs.append(_diff(line.line_no, "condition", po="ok", received=recv.condition))
    po_numbers = {l.line_no for l in po_lines}
    for inv in invoice_lines:
        if inv.line_no not in po_numbers:
            diffs.append(_diff(inv.line_no, "line_not_on_po", invoice=inv.quantity))
    want = expected_total(po_lines, received, basis)
    if grand_total is None or abs(grand_total - want) > tolerance:
        diffs.append(_diff(None, "grand_total", po=want, invoice=grand_total))
    return not diffs, diffs


def difference_text(d: dict, basis: str = "po_qty") -> str:
    """One difference in words, for notes, the vendor email and the Match panel: 'Line 1 unit price (excl. GST):
    PO ₹88,001, invoice ₹75,000'. basis received_qty (after "Close undelivered quantity") names what is EXPECTED:
    'Line 1 quantity: expected 1 (PO 2, 1 closed), invoice 2, received 1' and 'Grand total (incl. GST): expected
    ₹1,12,000 (for the quantity received), invoice ₹2,24,000'. Works on stored rows as they are."""
    label = MATCH_LABELS.get(d["field"], d["field"])
    where = f"Line {d['line_no']} {label[0].lower() + label[1:]}" if d.get("line_no") else label
    money = d["field"] in MONEY_FIELDS
    if basis == "received_qty" and d["field"] == "quantity" and d.get("received") is not None and d.get("po"):
        closed = _text(Decimal(d["po"]) - Decimal(d["received"]))
        text = f"{where}: expected {d['received']} (PO {d['po']}, {closed} closed)"
        if d.get("invoice") is not None:
            text += f", invoice {d['invoice']}"
        return text + f", received {d['received']}"
    if basis == "received_qty" and d["field"] == "grand_total" and d.get("po") is not None:
        text = f"{where}: expected {inr(Decimal(d['po']))} (for the quantity received)"
        return text + (f", invoice {inr(Decimal(d['invoice']))}" if d.get("invoice") is not None else "")
    parts = []
    for key, name in (("po", "PO"), ("invoice", "invoice"), ("received", "received")):
        value = d.get(key)
        if value is None:
            continue
        if money:
            value = inr(Decimal(value))
        elif d["field"] == "gst_percent":
            value = f"{value}%"
        elif d["field"] == "condition":
            value = value.replace("_", " ")
        parts.append(f"{name} {value}")
    return f"{where}: " + (", ".join(parts) if parts else "missing")


# ---------------------------------------------------------------- stages 11, 12: payable, UTR, rating (P4.1)
RUPEE = Decimal("1")
_UTR_RE = re.compile(r"^[A-Za-z0-9]{6,30}$")


@dataclass(frozen=True)
class Payable:
    """What the agent pays (owner decisions 29 Nov). gross = the invoice grand total; the penalty is a % of the
    invoice TAXABLE value (excl. GST, D1) per day late, capped, rounded to the rupee; net never goes below 0."""
    gross: Decimal
    taxable: Decimal
    days_late: int
    rate: Decimal            # % per day
    cap_pct: Decimal         # maximum %
    penalty: Decimal         # calculated
    waived: Decimal
    penalty_deducted: Decimal
    deductions: Decimal
    net: Decimal


def days_late(received, deliver_by, grace_days: int) -> int:
    """Counted from the day after Deliver by + grace days (stage 8 Q3): received on Deliver by + grace = 0."""
    return max(0, (received - deliver_by).days - int(grace_days or 0))


def penalty_amount(taxable: Decimal, rate: Decimal, cap_pct: Decimal, days: int) -> Decimal:
    pct = min(rate * days, cap_pct)
    return (taxable * pct / 100).quantize(RUPEE, rounding=ROUND_HALF_UP).quantize(CENT)


def payable(*, gross: Decimal, taxable: Decimal, rate: Decimal, cap_pct: Decimal, days: int,
            waived: Decimal = Decimal("0"), deductions: Decimal = Decimal("0")) -> Payable:
    penalty = penalty_amount(taxable, rate, cap_pct, days)
    waived = min(_money(waived), penalty)
    deducted = penalty - waived
    deductions = _money(deductions)
    net = max(Decimal("0.00"), _money(gross - deducted - deductions))
    return Payable(gross=_money(gross), taxable=_money(taxable), days_late=days, rate=rate, cap_pct=cap_pct,
                   penalty=penalty, waived=waived, penalty_deducted=deducted, deductions=deductions, net=net)


def utr_ok(value: str | None) -> bool:
    """UTR / payment reference: letters and digits only, 6 to 30 (stored as given)."""
    return bool(value) and bool(_UTR_RE.match(value))


def vendor_rating(orders: int, on_time: int, first_pass: int, exceptions: int, *,
                  w_on_time: Decimal = Decimal("0.5"), w_first_pass: Decimal = Decimal("0.3"),
                  w_exceptions: Decimal = Decimal("0.2")) -> Decimal | None:
    """D2 (owner decision 29 Nov): 1 + 4 x (w1 x on-time share + w2 x first-match-passed share
    + w3 x (1 - min(1, exceptions / orders))), one decimal. None before the first paid order."""
    if orders <= 0:
        return None
    n = Decimal(orders)
    score = (w_on_time * on_time / n + w_first_pass * first_pass / n
             + w_exceptions * (1 - min(Decimal("1"), Decimal(exceptions) / n)))
    value = (1 + 4 * score).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    return min(Decimal("5.0"), max(Decimal("1.0"), value))


# ---------------------------------------------------------------- money text
def inr(amount: Decimal) -> str:
    """Indian grouping: 120000 -> ₹1,20,000; 80000.5 -> ₹80,000.50."""
    whole, _, paise = f"{_money(amount):.2f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    text = ",".join(groups + [tail])
    return f"₹{text}" + ("" if paise == "00" else f".{paise}")
