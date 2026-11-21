"""Hybrid search with the access filter inside the SQL (design: Knowledge > Search)."""
import uuid

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ingestion.embedder import embedder, to_pgvector

RRF_K = 60  # standard constant for reciprocal rank fusion

_COMMON = """
    SELECT c.id AS chunk_id, c.document_id, c.version_id, v.version_number, d.title,
           c.section_title, c.page_number, c.content,
           1 - (c.embedding <=> CAST(CAST(:qvec AS text) AS vector)) AS similarity
    FROM document_chunks c
    JOIN documents d ON d.id = c.document_id
      AND d.status = 'active'
      AND c.version_id = d.current_version_id
    JOIN document_versions v ON v.id = c.version_id
    WHERE EXISTS (SELECT 1 FROM document_access a
                  WHERE a.document_id = d.id AND a.role_key = ANY(:roles))
"""

VECTOR_LEG = text(_COMMON + " ORDER BY c.embedding <=> CAST(CAST(:qvec AS text) AS vector) LIMIT :n")
KEYWORD_LEG = text(
    _COMMON
    + " AND c.content_tsv @@ websearch_to_tsquery('english', :q)"
    + " ORDER BY ts_rank_cd(c.content_tsv, websearch_to_tsquery('english', :q)) DESC LIMIT :n"
)


class Chunk(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    version: int
    title: str
    section_title: str | None
    page_number: int | None
    content: str
    similarity: float
    rank: float


async def search(
    session: AsyncSession, query: str, roles: list[str], k: int, candidates: int
) -> list[Chunk]:
    if not roles:
        return []  # no role, no documents
    qvec = to_pgvector(await embedder.embed_query(query))
    params = {"qvec": qvec, "roles": roles, "n": candidates, "q": query}
    vector_rows = (await session.execute(VECTOR_LEG, params)).mappings().all()
    keyword_rows = (await session.execute(KEYWORD_LEG, params)).mappings().all()

    scores: dict[uuid.UUID, float] = {}
    rows: dict[uuid.UUID, dict] = {}
    for leg in (vector_rows, keyword_rows):
        for position, row in enumerate(leg, start=1):
            scores[row["chunk_id"]] = scores.get(row["chunk_id"], 0.0) + 1.0 / (RRF_K + position)
            rows[row["chunk_id"]] = dict(row)

    best = sorted(scores, key=scores.get, reverse=True)[:k]
    return [
        Chunk(
            chunk_id=cid,
            document_id=rows[cid]["document_id"],
            version_id=rows[cid]["version_id"],
            version=rows[cid]["version_number"],
            title=rows[cid]["title"],
            section_title=rows[cid]["section_title"],
            page_number=rows[cid]["page_number"],
            content=rows[cid]["content"],
            similarity=round(float(rows[cid]["similarity"]), 4),
            rank=round(scores[cid], 6),
        )
        for cid in best
    ]
