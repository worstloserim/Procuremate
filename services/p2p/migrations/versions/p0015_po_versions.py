"""C3: PO versions (owner decisions 29 Nov; P2P_DESIGN.md section 4 stage 8 "amendments").

  po_versions                  one row per PO version: the snapshot (header + lines), what changed (old/new), the
                               reason (masked), the PDF (key, sha256, size), the email and who amended it.
                               UNIQUE (po_id, revision); request_id UNIQUE (a retry returns the same version).
                               Rev 0 (the original) is written at the first amendment; no data is inserted here.
  purchase_orders.revision     0 = never amended; the row and po_lines always hold the CURRENT version.

Upgrade only (owner decision): versions are financial records.
"""
from typing import Sequence, Union

from alembic import op

revision: str = "p0015"
down_revision: Union[str, Sequence[str], None] = "p0014"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE purchase_orders ADD COLUMN revision integer NOT NULL DEFAULT 0 CHECK (revision >= 0)")
    op.execute(
        """
        CREATE TABLE po_versions (
          id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
          po_id           uuid NOT NULL REFERENCES purchase_orders(id),
          revision        integer NOT NULL CHECK (revision >= 0),
          request_id      text UNIQUE,
          snapshot        jsonb NOT NULL,
          changes         jsonb NOT NULL DEFAULT '[]'::jsonb,
          reason          text,
          pdf_storage_key text NOT NULL,
          pdf_sha256      text NOT NULL,
          pdf_size_bytes  integer NOT NULL CHECK (pdf_size_bytes > 0),
          email_id        uuid REFERENCES email_messages(id),
          amended_by      text NOT NULL,
          created_at      timestamptz NOT NULL DEFAULT now(),
          UNIQUE (po_id, revision),
          CHECK ((revision = 0) = (reason IS NULL))
        )
        """
    )


def downgrade() -> None:
    raise RuntimeError("p0015 is upgrade only (owner decision): PO versions are financial records.")
