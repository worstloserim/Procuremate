"""Field checks for master data (docs/P2P_DESIGN.md section 3). Used by both the form APIs and the
CSV import, so a wrong value gives the same message everywhere.

Each entity has a spec: field name -> Field(convert, required, default). clean() runs every check and
returns ALL problems at once (FieldError list), not only the first one.
"""
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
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
