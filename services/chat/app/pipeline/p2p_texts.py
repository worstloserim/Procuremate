"""Fixed replies of the purchase dialog added for "waiting for the partner" and "the same order again"
(owner decisions 2 Dec). They live in one place so a later Hinglish batch can translate them here.

Placeholders: {draft} = one line from draft_line(), {day} / {date} = a readable date, {days} = the reuse window.
"""
from datetime import date

KEPT_FOR_CODES = "Okay, I have kept your request: {draft}. Send me the project code and task code here any time."
KEPT_FOR_CONFIRM = "Okay, I have kept your request: {draft}. Reply yes here any time to send it for approval."
EARLIER_OFFER = "Your earlier request from {day} (not sent for approval): {draft}. Shall I use it again?"
EARLIER_SHORT = "Shall I use your earlier request again: {draft}?"
NO_EARLIER = "I could not find an earlier purchase request from the last {days} days."
DATE_PASSED = "The earlier need-by date ({date}) has passed."
STARTED_ELSEWHERE = "This request was started again in a newer chat. Please continue there."

USE_EARLIER = {"label": "Use this request", "reply": "Use my earlier request"}
START_NEW = {"label": "Start a new one", "reply": "Start a new request"}

ADDRESS_CHARS = 60            # owner decision 3 (2 Dec): the address text is cut at 60 characters


def day_text(value: str | date | None, *, year: bool = True) -> str:
    """'2026-12-11' -> '11 Dec 2026' (or '11 Dec')."""
    if not value:
        return ""
    d = value if isinstance(value, date) else date.fromisoformat(str(value)[:10])
    return f"{d.day} {d.strftime('%b')}" + (f" {d.year}" if year else "")


def short_address(text: str | None) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= ADDRESS_CHARS else text[:ADDRESS_CHARS - 1].rstrip() + "…"


def draft_line(d: dict) -> str:
    """'2 × Laptop Dell 5440 (IT001), delivery to Delhi, need-by 11 Dec 2026' (what is known, in this order)."""
    name, code = d.get("item_name") or d.get("sourcing_item"), d.get("item_code")
    item = f"{name} ({code})" if name and code else (name or code or "the item")
    parts = [f"{d['quantity']} × {item}" if d.get("quantity") else item]
    if d.get("delivery_location"):
        parts.append(f"delivery to {short_address(d['delivery_location'])}")
    if d.get("need_by"):
        parts.append(f"need-by {day_text(d['need_by'])}")
    return ", ".join(parts)
