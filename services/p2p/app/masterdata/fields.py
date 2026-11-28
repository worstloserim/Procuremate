"""Field checks for master data (docs/P2P_DESIGN.md section 3). Used by both the form APIs and the
CSV import, so a wrong value gives the same message everywhere.

Each entity has a spec: field name -> Field(convert, required, default). clean() runs every check and
returns ALL problems at once (FieldError list), not only the first one.
"""
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

# A2: trimmed, upper case, 1-30 letters/digits/-/_ (PRJ-001, T01, ITM-42, V0001)
CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,29}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
MAX_MONEY = Decimal("999999999999.99")   # numeric(14,2)
CENT = Decimal("0.01")


@dataclass(frozen=True)
class FieldError:
    field: str
    message: str


class Invalid(Exception):
    """One or more fields are wrong. errors lists every problem."""

    def __init__(self, errors: list[FieldError]) -> None:
        super().__init__("; ".join(f"{e.field}: {e.message}" for e in errors))
        self.errors = errors


@dataclass(frozen=True)
class Field:
    convert: Callable[[Any], Any]
    required: bool = False
    default: Any = None


# ---------------------------------------------------------------- converters (raise ValueError)
def code(value) -> str:
    s = str(value).strip().upper()
    if not CODE_RE.match(s):
        raise ValueError("use 1-30 letters, digits, - or _ (for example PRJ-001)")
    return s


def text(max_len: int = 200):
    def convert(value) -> str:
        s = str(value).strip()
        if len(s) > max_len:
            raise ValueError(f"at most {max_len} characters")
        return s
    return convert


def one_of(*allowed: str):
    def convert(value) -> str:
        s = str(value).strip().lower()
        if s not in allowed:
            raise ValueError(f"must be one of: {', '.join(allowed)}")
        return s
    return convert


def money(value) -> Decimal:
    """INR with at most 2 decimals, 0 or more (A3). Commas are allowed: 1,20,000.50"""
    try:
        d = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        raise ValueError("must be an amount such as 120000.50") from None
    if not d.is_finite() or d < 0:
        raise ValueError("must be 0 or more")
    if d != d.quantize(CENT):
        raise ValueError("at most 2 decimals")
    if d > MAX_MONEY:
        raise ValueError("is too large")
    return d.quantize(CENT)


def whole(max_value: int):
    def convert(value) -> int:
        if isinstance(value, bool):
            raise ValueError("must be a whole number")
        try:
            n = int(str(value).strip())
        except ValueError:
            raise ValueError("must be a whole number") from None
        if not 0 <= n <= max_value:
            raise ValueError(f"must be between 0 and {max_value}")
        return n
    return convert


def email(value) -> str:
    s = str(value).strip().lower()
    if len(s) > 255 or not EMAIL_RE.match(s):
        raise ValueError("is not a valid email address")
    return s


def pan(value) -> str:
    s = str(value).strip().upper()
    if not PAN_RE.match(s):
        raise ValueError("is not a valid PAN (5 letters, 4 digits, 1 letter)")
    return s


def gstin(value) -> str:
    s = str(value).strip().upper()
    if not GSTIN_RE.match(s):
        raise ValueError("is not a valid GSTIN (15 characters)")
    return s


def percent(value) -> Decimal:
    """A % of the PO value: more than 0, at most 100, at most 2 decimals (penalty terms, P1.3c)."""
    try:
        d = Decimal(str(value).replace("%", "").strip())
    except InvalidOperation:
        raise ValueError("must be a percentage such as 0.5") from None
    if not d.is_finite() or d <= 0 or d > 100:
        raise ValueError("must be more than 0 and at most 100")
    if d != d.quantize(CENT):
        raise ValueError("at most 2 decimals")
    return d.quantize(CENT)


def yes_no(value) -> bool:
    if isinstance(value, bool):
        return value
    s = str(value).strip().lower()
    if s in ("true", "yes", "1"):
        return True
    if s in ("false", "no", "0"):
        return False
    raise ValueError("must be yes or no")


# ---------------------------------------------------------------- PO number format (company details)
# Tokens: {YYYY} 2026, {YY} 26, {MM} 04, {FY} Indian financial year April-March (2026-27),
# {SEQ:n} the PO sequence with n digits (1-9). {SEQ:n} is required exactly once, so two POs never get
# the same number. Everything else must be letters, digits or / - _ .
# The same rules are in frontend/src/lib/masterdata.js (poNumberPreview), so the page shows the preview.
PO_TOKEN_RE = re.compile(r"\{([A-Z]+)(?::(\d+))?\}")
PO_LITERAL_RE = re.compile(r"^[A-Za-z0-9/_.-]*$")
PO_FORMAT_DEFAULT = "PO/{FY}/{SEQ:5}"


def financial_year(on: date) -> str:
    """April to March: 15 Mar 2026 -> 2025-26, 1 Apr 2026 -> 2026-27."""
    start = on.year if on.month >= 4 else on.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def po_format(value) -> str:
    s = str(value).strip()
    if len(s) > 40:
        raise ValueError("at most 40 characters")
    seq = 0
    for match in PO_TOKEN_RE.finditer(s):
        name, digits = match.group(1), match.group(2)
        if name == "SEQ":
            if digits is None or not 1 <= int(digits) <= 9:
                raise ValueError("write the sequence as {SEQ:n} with n from 1 to 9, for example {SEQ:5}")
            seq += 1
        elif name not in ("YYYY", "YY", "MM", "FY") or digits is not None:
            raise ValueError(f"unknown part {match.group(0)}; use {{YYYY}}, {{YY}}, {{MM}}, {{FY}} or {{SEQ:n}}")
    if seq != 1:
        raise ValueError("must contain {SEQ:n} exactly once, for example PO/{FY}/{SEQ:5}")
    if not PO_LITERAL_RE.match(PO_TOKEN_RE.sub("", s)):
        raise ValueError("outside the {...} parts use only letters, digits, / - _ .")
    return s


def po_number(fmt: str, seq: int, on: date) -> str:
    """The PO number for one sequence value and date. Phase 2 uses this when a PO is raised."""
    def part(match: re.Match) -> str:
        name, digits = match.group(1), match.group(2)
        return {"YYYY": f"{on.year:04d}", "YY": f"{on.year % 100:02d}", "MM": f"{on.month:02d}",
                "FY": financial_year(on)}.get(name) or f"{seq:0{int(digits)}d}"
    return PO_TOKEN_RE.sub(part, fmt)


def po_prefix(fmt: str, on: date) -> str:
    """The PO number of this date WITHOUT its sequence: the key of the gapless counter (P2.4, po_counters).
    PO/{FY}/{SEQ:5} -> 'PO/2026-27/', so the count restarts when the financial year changes on 1 April;
    a format without year parts never restarts."""
    return PO_TOKEN_RE.sub(lambda m: "" if m.group(1) == "SEQ" else po_number(m.group(0), 0, on), fmt)


def user_id(value) -> uuid.UUID:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value).strip())
    except ValueError:
        raise ValueError("is not a valid user id") from None


# ---------------------------------------------------------------- specs per entity
PROJECT = {
    "project_code": Field(code, required=True),
    "name": Field(text(), required=True),
    "status": Field(one_of("active", "closed"), default="active"),
}
TASK = {
    "task_code": Field(code, required=True),
    "name": Field(text(), required=True),
    "status": Field(one_of("active", "closed"), default="active"),
}
ITEM = {
    "item_code": Field(code, required=True),
    "name": Field(text(), required=True),
    "description": Field(text(2000)),
    "unit": Field(text(30), default="each"),
    "category": Field(text(100)),
    "item_type": Field(one_of("goods", "repair_service"), required=True),
    "status": Field(one_of("active", "inactive"), default="active"),   # A1
}
VENDOR = {
    "vendor_code": Field(code),               # blank -> next V#### from vendor_code_seq
    "name": Field(text(), required=True),
    "contact_person": Field(text(150)),
    "quote_email": Field(email),
    "accounts_email": Field(email),
    "phone": Field(text(30)),
    "gstin": Field(gstin),                    # unique when given
    "pan": Field(pan),                        # not unique
    "address": Field(text(500)),
    "payment_terms_days": Field(whole(365)),  # A4
    "status": Field(one_of("active", "inactive"), default="active"),   # A5: no "blocked"
}
VENDOR_ITEM = {
    "latest_price": Field(money, required=True),
    "lead_time_days": Field(whole(3650)),
    "warranty": Field(text(200)),
    "status": Field(one_of("active", "inactive"), default="active"),   # A1
}
# P1.3c. Both percentages are % of the PO value (owner decision, 24 Nov).
PENALTY = {
    "penalty_pct_per_day": Field(percent, required=True),
    "max_penalty_pct": Field(percent, required=True),
    "grace_days": Field(whole(365), default=0),
    "status": Field(one_of("active", "inactive"), default="active"),
}
FINANCE_AGENT = {
    "status": Field(one_of("active", "away"), default="active"),
    "p2p_skill": Field(yes_no, default=True),
}
COMPANY = {
    "legal_name": Field(text(), required=True),
    "gstin": Field(gstin, required=True),
    "billing_address": Field(text(500), required=True),
    "po_number_format": Field(po_format, default=PO_FORMAT_DEFAULT),
}
DELIVERY_ADDRESS = {
    "label": Field(text(60), required=True),
    "address": Field(text(500), required=True),
    "city": Field(text(60)),      # optional (P2.1, owner decision 27 Nov): the only location vendors see in an RFQ
}
MAILBOX = {
    "address": Field(email, required=True),
}


def clean(spec: dict[str, Field], raw: dict, *, partial: bool = False) -> dict:
    """Check and convert raw values. partial=True (PUT): only the fields that were given.
    Blank text counts as "not given". Raises Invalid with every problem found."""
    out, errors = {}, []
    for name, f in spec.items():
        if name not in raw and partial:
            continue
        value = raw.get(name)
        if isinstance(value, str) and not value.strip():
            value = None
        if value is None:
            if f.required:
                errors.append(FieldError(name, "is required"))
            else:
                out[name] = f.default
            continue
        try:
            out[name] = f.convert(value)
        except ValueError as error:
            errors.append(FieldError(name, str(error)))
    if errors:
        raise Invalid(errors)
    return out


def normal_name(name: str) -> str:
    """For the CSV vendor name match (A9): trimmed, repeated spaces collapsed, lower case."""
    return " ".join(name.split()).lower()


def mask_id(value: str | None) -> str | None:
    """PAN, GSTIN, phone in audit events: keep only the last 4 characters (section 13)."""
    if not value:
        return value
    return "*" * max(len(value) - 4, 0) + value[-4:]


# Free text in audit events (P1.6: a rejection reason). GSTIN first: it contains a PAN.
_TEXT_MASKS = (
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), lambda m: "[email]"),
    (re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b", re.IGNORECASE), lambda m: mask_id(m.group())),
    (re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b", re.IGNORECASE), lambda m: mask_id(m.group())),
    (re.compile(r"(?<!\w)\+?\d[\d -]{8,}\d\b"), lambda m: mask_id(re.sub(r"\D", "", m.group()))),
)


def mask_text(value: str | None) -> str | None:
    """Emails become [email]; PAN, GSTIN and phone numbers keep only their last 4 characters."""
    if not value:
        return value
    for pattern, replace in _TEXT_MASKS:
        value = pattern.sub(replace, value)
    return value
