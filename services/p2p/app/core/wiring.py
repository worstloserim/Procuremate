"""Swappable parts, chosen from settings in one place (same idea as Chat's wiring.py)."""
from functools import lru_cache

from app.mail.adapter import GraphMailAdapter, MailAdapter, SimulatorMailAdapter
from app.settings import Settings, get_settings
from app.filestore.object_store import LocalFolderStore, ObjectStore, S3ObjectStore


def build_mail_adapter(mode: str) -> MailAdapter:
    if mode == "simulator":
        return SimulatorMailAdapter()
    if mode == "graph":
        return GraphMailAdapter()
    raise ValueError(f"unknown MAIL_MODE: {mode}")


@lru_cache
def get_mail_adapter() -> MailAdapter:
    return build_mail_adapter(get_settings().mail_mode)


def build_store(settings: Settings) -> ObjectStore:
    """P2.2 quote PDFs. STORAGE_BACKEND=local (default): folder P2P_STORAGE_DIR. s3: MinIO / S3-compatible."""
    if settings.storage_backend == "s3":
        return S3ObjectStore.from_settings(settings)
    return LocalFolderStore(settings.p2p_storage_dir)


@lru_cache
def get_store() -> ObjectStore:
    return build_store(get_settings())
