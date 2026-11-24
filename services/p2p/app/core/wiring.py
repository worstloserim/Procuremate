"""Swappable parts, chosen from settings in one place (same idea as Chat's wiring.py)."""
from functools import lru_cache

from app.mail.adapter import GraphMailAdapter, MailAdapter, SimulatorMailAdapter
from app.settings import get_settings


def build_mail_adapter(mode: str) -> MailAdapter:
    if mode == "simulator":
        return SimulatorMailAdapter()
    if mode == "graph":
        return GraphMailAdapter()
    raise ValueError(f"unknown MAIL_MODE: {mode}")


@lru_cache
def get_mail_adapter() -> MailAdapter:
    return build_mail_adapter(get_settings().mail_mode)
