"""knowledge tables (design: Service LLD Knowledge > Data model) + outbox

Revision ID: k0001
Revises:
Create Date: 2026-11-14
"""
from typing import Sequence, Union

from alembic import op

revision: str = "k0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(
        """
        CREATE TABLE documents (
          id                 uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          title              varchar(255) NOT NULL,
          description        text,
          status             varchar(20) NOT NULL DEFAULT 'processing'
                             CHECK (status IN ('processing','active','failed','retired')),
          current_version_id uuid,
          created_by         uuid NOT NULL,
          created_at         timestamptz NOT NULL DEFAULT now(),
          updated_at         timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE document_versions (
          id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          document_id       uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
          version_number    int NOT NULL,
          original_filename varchar(255) NOT NULL,
          file_type         varchar(10) NOT NULL CHECK (file_type IN ('pdf','docx','md','txt')),
          storage_key       text NOT NULL,
          file_sha256       char(64) NOT NULL,
          file_size_bytes   bigint NOT NULL,
          status            varchar(20) NOT NULL DEFAULT 'processing'
                            CHECK (status IN ('processing','ready','failed','superseded')),
          error_message     text,
          chunk_count       int,
          effective_date    date,
          uploaded_by       uuid NOT NULL,
          created_at        timestamptz NOT NULL DEFAULT now(),
          processed_at      timestamptz,
          UNIQUE (document_id, version_number)
        )
        """
    )
    op.execute(
        """
        ALTER TABLE documents ADD CONSTRAINT fk_documents_current_version
          FOREIGN KEY (current_version_id) REFERENCES document_versions(id)
        """
    )
    op.execute(
        """
        CREATE TABLE document_chunks (
          id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          document_id   uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
          version_id    uuid NOT NULL REFERENCES document_versions(id) ON DELETE CASCADE,
          chunk_index   int NOT NULL,
          section_title text,
          page_number   int,
          content       text NOT NULL,
          token_count   int,
          embedding     vector(768) NOT NULL,
          content_tsv   tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
          created_at    timestamptz NOT NULL DEFAULT now(),
          UNIQUE (version_id, chunk_index)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX idx_chunks_embedding_hnsw ON document_chunks
          USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)
        """
    )
    op.execute("CREATE INDEX idx_chunks_tsv ON document_chunks USING gin (content_tsv)")
    op.execute("CREATE INDEX idx_chunks_document ON document_chunks (document_id)")
    op.execute(
        """
        CREATE TABLE document_access (
          id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
          role_key    varchar(50) NOT NULL,
          created_at  timestamptz NOT NULL DEFAULT now(),
          UNIQUE (document_id, role_key)
        )
        """
    )
    op.execute("CREATE INDEX idx_access_role ON document_access (role_key, document_id)")
    op.execute(
        """
        CREATE TABLE outbox_events (
          id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
          event_id      uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
          event_type    text NOT NULL,
          payload       jsonb NOT NULL,
          request_id    text,
          occurred_at   timestamptz NOT NULL DEFAULT now(),
          sent_at       timestamptz,
          attempts      int NOT NULL DEFAULT 0
        )
        """
    )
    op.execute("CREATE INDEX ix_outbox_unsent ON outbox_events (id) WHERE sent_at IS NULL")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS outbox_events")
    op.execute("DROP TABLE IF EXISTS document_access")
    op.execute("DROP TABLE IF EXISTS document_chunks")
    op.execute("ALTER TABLE documents DROP CONSTRAINT IF EXISTS fk_documents_current_version")
    op.execute("DROP TABLE IF EXISTS document_versions")
    op.execute("DROP TABLE IF EXISTS documents")
