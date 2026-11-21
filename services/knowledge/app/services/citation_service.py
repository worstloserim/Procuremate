"""Is a cited document still active, at that version, and readable by this user?"""
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

CHECK = text(
    """
    SELECT d.id, d.status, d.current_version_id,
           EXISTS (SELECT 1 FROM document_access a
                   WHERE a.document_id = d.id AND a.role_key = ANY(:roles)) AS readable
    FROM documents d
    WHERE d.id = ANY(:ids)
    """
)


async def validate(
    session: AsyncSession, citations: list[tuple[uuid.UUID, uuid.UUID]], roles: list[str]
) -> list[tuple[uuid.UUID, uuid.UUID, str]]:
    """Returns the invalid ones with a reason."""
    ids = list({doc_id for doc_id, _ in citations})
    found = {
        row["id"]: row
        for row in (await session.execute(CHECK, {"ids": ids, "roles": roles})).mappings()
    }
    invalid = []
    for doc_id, version_id in citations:
        row = found.get(doc_id)
        if row is None or not row["readable"]:
            invalid.append((doc_id, version_id, "not_readable"))  # missing and forbidden look the same
        elif row["status"] != "active":
            invalid.append((doc_id, version_id, "not_active"))
        elif row["current_version_id"] != version_id:
            invalid.append((doc_id, version_id, "outdated_version"))
    return invalid
