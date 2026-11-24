"""Ingestion of one document version (design: Knowledge > Upload and ingestion).

Behind the IngestQueue interface: now it runs in this process right after the upload;
later a RabbitMQ consumer calls the same ingest() function.
"""
import logging
import uuid
from datetime import datetime, timezone
from typing import Protocol

from ff_observability.request_id import get_request_id
from sqlalchemy import text

from app import usage
from app.db import SessionLocal
from app.events.publisher import publish
from app.ingestion.chunking import chunk_sections
from app.ingestion.embedder import EmbeddingUnavailable, embedder, to_pgvector
from app.ingestion.extractors import IngestError, extract
from app.models import Document, DocumentVersion
from app.settings import get_settings
from app.storage.object_store import ObjectStore

log = logging.getLogger("knowledge.ingest")

INSERT_CHUNK = text(
    """
    INSERT INTO document_chunks
      (document_id, version_id, chunk_index, section_title, page_number, content, token_count, embedding)
    VALUES
      (:document_id, :version_id, :chunk_index, :section_title, :page_number, :content, :token_count,
       CAST(CAST(:embedding AS text) AS vector))
    """
)


class IngestQueue(Protocol):
    async def submit(self, version_id: uuid.UUID) -> None: ...


class InProcessIngestQueue:
    """Runs ingestion in this service. Swap for a RabbitMQ publisher later."""

    def __init__(self, store: ObjectStore) -> None:
        self.store = store

    async def submit(self, version_id: uuid.UUID) -> None:
        await ingest(version_id, self.store, request_id=get_request_id())


async def _mark_failed(session, version: DocumentVersion, message: str) -> None:
    version.status = "failed"
    version.error_message = message
    version.processed_at = datetime.now(timezone.utc)
    document = await session.get(Document, version.document_id)
    if document is not None and document.current_version_id is None:
        document.status = "failed"  # no older version keeps serving
    publish(session, "document.failed", document_id=str(version.document_id), version_id=str(version.id))
    await session.commit()


async def ingest(version_id: uuid.UUID, store: ObjectStore, *, request_id: str | None = None) -> None:
    """Background work: its own usage context (uploader, upload request id); the embedding rows are
    written in their own session when it closes, whatever the result."""
    async with SessionLocal() as session:
        version = await session.get(DocumentVersion, version_id)
        uploader = version.uploaded_by if version is not None else None
    async with usage.context(uploader, None, request_id):
        await _ingest(version_id, store)


async def _ingest(version_id: uuid.UUID, store: ObjectStore) -> None:
    settings = get_settings()
    async with SessionLocal() as session:
        version = await session.get(DocumentVersion, version_id)
        if version is None or version.status == "ready":
            return  # already done (a redelivered message later)
        log.info("ingest_started", extra={"version_id": str(version_id)})
        try:
            raw = await store.get(version.storage_key)
            sections = extract(version.file_type, raw)
            if sum(len(s.text) for s in sections) < settings.min_text_chars:
                raise IngestError("No extractable text. Scanned files are not supported yet.")
            drafts = chunk_sections(
                version.file_type, sections,
                size=settings.chunk_size_chars, overlap=settings.chunk_overlap_chars,
            )
            vectors = await embedder.embed_documents([d.text for d in drafts])
        except IngestError as error:
            log.warning("ingest_failed", extra={"version_id": str(version_id), "reason": str(error)})
            await _mark_failed(session, version, str(error))
            return
        except EmbeddingUnavailable:
            log.exception("ingest_embedding_unavailable", extra={"version_id": str(version_id)})
            await _mark_failed(session, version, "Embedding service unavailable. Upload again later.")
            return

        now = datetime.now(timezone.utc)
        # One transaction: chunks, version ready, document switched to this version.
        await session.execute(
            text("DELETE FROM document_chunks WHERE version_id = :v"), {"v": version.id}
        )
        await session.execute(
            INSERT_CHUNK,
            [
                {
                    "document_id": version.document_id,
                    "version_id": version.id,
                    "chunk_index": d.index,
                    "section_title": d.section_title,
                    "page_number": d.page_number,
                    "content": d.text,
                    "token_count": len(d.text) // 4,  # rough: about 4 characters per token
                    "embedding": to_pgvector(vector),
                }
                for d, vector in zip(drafts, vectors)
            ],
        )
        version.status = "ready"
        version.chunk_count = len(drafts)
        version.processed_at = now

        document = await session.get(Document, version.document_id)
        previous = document.current_version_id
        document.current_version_id = version.id
        document.status = "active"
        document.updated_at = now
        if previous and previous != version.id:
            old = await session.get(DocumentVersion, previous)
            if old is not None:
                old.status = "superseded"
            await session.execute(
                text("DELETE FROM document_chunks WHERE version_id = :v"), {"v": previous}
            )
        publish(session, "document.ingested",
                document_id=str(version.document_id), version_id=str(version.id))
        await session.commit()
        log.info("ingest_finished", extra={"version_id": str(version_id), "chunks": len(drafts)})
