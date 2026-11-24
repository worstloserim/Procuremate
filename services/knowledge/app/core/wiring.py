"""Which implementation plugs into each interface. Change the plug here, nothing else."""
from app.ingestion.worker import InProcessIngestQueue, IngestQueue
from app.settings import Settings, get_settings
from app.storage.object_store import LocalFolderStore, ObjectStore, S3ObjectStore


def build_store(settings: Settings) -> ObjectStore:
    """STORAGE_BACKEND=local (default): a folder. STORAGE_BACKEND=s3: MinIO / S3-compatible storage."""
    if settings.storage_backend == "s3":
        return S3ObjectStore.from_settings(settings)
    return LocalFolderStore(settings.storage_dir)


store: ObjectStore = build_store(get_settings())
ingest_queue: IngestQueue = InProcessIngestQueue(store)  # later: RabbitMQ publisher (batch 8)
