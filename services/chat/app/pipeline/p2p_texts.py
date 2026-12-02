"""Helpers for the purchase dialog texts (owner decisions 2 Dec). The texts themselves, in English and Hinglish,
are in app/texts.py (keys p.kept_codes, p.earlier_offer, ...). The button reply texts stay English: code matches
them; only the labels are translated (texts.label)."""
from datetime import date

from app import texts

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
    item = f"{name} ({code})" if name and code else (name or code or texts.say("p.line_item"))
    parts = [f"{d['quantity']} × {item}" if d.get("quantity") else item]
    if d.get("delivery_location"):
        parts.append(texts.say("p.line_delivery", address=short_address(d["delivery_location"])))
    if d.get("need_by"):
        parts.append(texts.say("p.line_need_by", date=day_text(d["need_by"])))
    return ", ".join(parts)
