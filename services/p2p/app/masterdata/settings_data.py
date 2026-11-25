"""Company details and the P2P mailbox (docs/P2P_DESIGN.md section 3; Batch P1.3c).

Both are single rows of the existing settings table (p0001): key 'company' and key 'mailbox'. A PUT sends the
whole value; it is checked, saved, and ONE p2p.master_data_changed event with the changed fields goes to the
outbox in the same transaction (rule 10). Saving the same value again writes no event (rule 12).
Nothing is deleted: there is no "remove company details", only a new value.

The mailbox address is the sender of every P2P email (app/tools/mail.py, P1.6); with MAIL_MODE=simulator the
emails only go to the email_messages table. Phase 2 sends from this address through Graph (MAIL_MODE=graph).
"""
import logging
import uuid
from datetime import date, datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.events.publisher import publish
from app.masterdata import fields as F
from app.masterdata.service import MasterDataError
from app.models import Setting

log = logging.getLogger("p2p.masterdata")

COMPANY, MAILBOX = "company", "mailbox"
MAX_DELIVERY_ADDRESSES = 20
MASKED = {"gstin"}   # last 4 characters only in audit events, same as vendors (section 13)


def _invalid(errors: list[F.FieldError]) -> MasterDataError:
    return MasterDataError(422, "invalid_fields", "Some fields are not valid.", field=errors[0].field,
                           details={"errors": [{"field": e.field, "message": e.message} for e in errors]})


def clean_company(raw: dict) -> dict:
    """Every field checked; all problems come back at once."""
    errors: list[F.FieldError] = []
    try:
        values = F.clean(F.COMPANY, raw)
    except F.Invalid as error:
        values, errors = {}, list(error.errors)

    addresses = raw.get("delivery_addresses") or []
    if not isinstance(addresses, list) or not addresses:
        errors.append(F.FieldError("delivery_addresses", "add at least one delivery address"))
        addresses = []
    elif len(addresses) > MAX_DELIVERY_ADDRESSES:
        errors.append(F.FieldError("delivery_addresses", f"at most {MAX_DELIVERY_ADDRESSES} addresses"))
        addresses = []
    cleaned, labels = [], set()
    for i, entry in enumerate(addresses, start=1):
        try:
            one = F.clean(F.DELIVERY_ADDRESS, entry if isinstance(entry, dict) else {})
        except F.Invalid as error:
            errors += [F.FieldError(f"delivery_addresses[{i}].{e.field}", e.message) for e in error.errors]
            continue
        if one["label"].lower() in labels:
            errors.append(F.FieldError(f"delivery_addresses[{i}].label", "is used twice"))
        labels.add(one["label"].lower())
        cleaned.append(one)
    if errors:
        raise _invalid(errors)
    return {**values, "delivery_addresses": cleaned}   # the first address is the default


def clean_mailbox(raw: dict) -> dict:
    try:
        return F.clean(F.MAILBOX, raw)
    except F.Invalid as error:
        raise _invalid(list(error.errors)) from None


def _mask(values: dict | None) -> dict | None:
    if values is None:
        return None
    return {k: (F.mask_id(v) if k in MASKED else v) for k, v in values.items()}


async def get_value(session: AsyncSession, key: str) -> dict | None:
    row = await session.get(Setting, key)
    return dict(row.value) if row else None


async def save(session: AsyncSession, actor: uuid.UUID, key: str, value: dict) -> str:
    """Store the new value. Returns created | updated | unchanged."""
    row = await session.get(Setting, key)
    old = dict(row.value) if row else None
    if old == value:
        return "unchanged"
    if row is None:
        session.add(Setting(key=key, value=value, updated_by=actor))
        action, old_part, new_part = "created", None, value
    else:
        row.value = value   # a new dict object, so SQLAlchemy sees the change
        row.updated_at, row.updated_by = datetime.now(timezone.utc), actor
        changed = [k for k in sorted(set(old) | set(value)) if old.get(k) != value.get(k)]
        action = "updated"
        old_part, new_part = {k: old.get(k) for k in changed}, {k: value.get(k) for k in changed}
    await session.flush()
    publish(session, "p2p.master_data_changed", entity=key, code=key.upper(), action=action,
            old=_mask(old_part), new=_mask(new_part), changed_by=str(actor))
    log.info("master_data_changed", extra={"entity": key, "code": key.upper(), "action": action,
                                            "fields": len(new_part)})
    return action


def company_view(value: dict | None, today: date | None = None) -> dict:
    """GET /master/company. po_number_example: what the first PO number would look like today."""
    today = today or date.today()
    example = F.po_number(value["po_number_format"], 1, today) if value else None
    return {"company": value, "po_format_default": F.PO_FORMAT_DEFAULT, "po_number_example": example}
