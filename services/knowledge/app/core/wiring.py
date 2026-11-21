"""Which implementation plugs into each interface. Change the plug here, nothing else."""
from app.ingestion.worker import InProcessIngestQueue, IngestQueue
from app.settings import get_settings
from app.storage.object_store import LocalFolderStore, ObjectStore

store: ObjectStore = LocalFolderStore(get_settings().storage_dir)  # later: S3-compatible store
ingest_queue: IngestQueue = InProcessIngestQueue(store)          # later: RabbitMQ publisher
