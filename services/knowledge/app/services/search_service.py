"""Hybrid search with the access filter inside the SQL (design: Knowledge > Search).

Order of work (P5, owner decision 2 Dec, option b):
  1. the Ollama embedding of the question and the keyword SQL run at the same time (an HTTP call and ONE query:
     never two queries on the same session at once);
  2. the vector SQL runs after the embedding, as before;
  3. RRF fusion as before (vector list first, then keyword list, so ties keep the same order);
  4. the keyword leg no longer has the question vector when it runs, so the cosine similarity of chunks found only
     by keywords is read afterwards with the same expression (same numbers as before).
If the embedding fails, its error is raised exactly as before (even when the keyword SQL also failed).

P5 pipeline monitor (demo only): question, embed_query, keyword_search, vector_search and rrf_fusion are sent as
"rag" events (counts, ranks, scores, document title and section, and the document's access roles for Chat's
per-viewer filter). Never the chunk text or the question. Off = nothing is sent and no extra query runs.
"""
import asyncio
import logging
import time
import uuid

from ff_observability import pipeline_events as monitor
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ingestion.embedder import embedder, to_pgvector

log = logging.getLogger("knowledge.search")

RRF_K = 60  # standard constant for reciprocal rank fusion
MONITOR_TOP = 10

_FROM = """
    FROM document_chunks c
    JOIN documents d ON d.id = c.document_id
      AND d.status = 'active'
      AND c.version_id = d.current_version_id
    JOIN document_versions v ON v.id = c.version_id
    WHERE EXISTS (SELECT 1 FROM document_access a
                  WHERE a.document_id = d.id AND a.role_key = ANY(:roles))
"""
_COLUMNS = """
    SELECT c.id AS chunk_id, c.document_id, c.version_id, v.version_number, d.title,
           c.section_title, c.page_number, c.content"""
_SIMILARITY = "1 - (c.embedding <=> CAST(CAST(:qvec AS text) AS vector))"

VECTOR_LEG = text(_COLUMNS + f", {_SIMILARITY} AS similarity" + _FROM
                  + " ORDER BY c.embedding <=> CAST(CAST(:qvec AS text) AS vector) LIMIT :n")
KEYWORD_LEG = text(
    _COLUMNS + _FROM
    + " AND c.content_tsv @@ websearch_to_tsquery('english', :q)"
    + " ORDER BY ts_rank_cd(c.content_tsv, websearch_to_tsquery('english', :q)) DESC LIMIT :n"
)
SIMILARITY_OF = text(f"SELECT c.id AS chunk_id, {_SIMILARITY} AS similarity FROM document_chunks c "
                     "WHERE c.id = ANY(:ids)")
ACCESS_OF = text("SELECT document_id, array_agg(role_key ORDER BY role_key) AS roles FROM document_access "
                 "WHERE document_id = ANY(:ids) GROUP BY document_id")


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


def _ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


async def _embed(query: str) -> list[float]:
    started = time.perf_counter()
    monitor.emit("rag", "embed_query", "running")
    try:
        vector = await embedder.embed_query(query)
    except Exception:
        monitor.emit("rag", "embed_query", "done", ms=_ms(started), result="EMBEDDING_UNAVAILABLE")
        raise
    monitor.emit("rag", "embed_query", "done", ms=_ms(started), result="continue",
                 detail={"model": embedder._model_name, "dim": len(vector)})
    return vector


async def _keyword_and_embedding(session: AsyncSession, query: str, params: dict):
    """Keyword SQL while Ollama embeds the question. The embedding's error always wins (as when it ran first)."""
    embedding = asyncio.ensure_future(_embed(query))
    started = time.perf_counter()
    monitor.emit("rag", "keyword_search", "running")
    try:
        keyword_rows = (await session.execute(KEYWORD_LEG, params)).mappings().all()
    except asyncio.CancelledError:
        embedding.cancel()
        raise
    except Exception:
        (outcome,) = await asyncio.gather(embedding, return_exceptions=True)
        if isinstance(outcome, Exception):
            raise outcome
        raise
    monitor.emit("rag", "keyword_search", "done", ms=_ms(started), result="continue",
                 detail={"hits": len(keyword_rows)})
    return keyword_rows, await embedding


async def search(
    session: AsyncSession, query: str, roles: list[str], k: int, candidates: int
) -> list[Chunk]:
    if not roles:
        return []  # no role, no documents
    monitor.emit("rag", "question", "running")
    monitor.emit("rag", "question", "done", ms=0, result="continue", detail={"chars": len(query)})
    params = {"roles": roles, "n": candidates, "q": query}
    keyword_rows, vector = await _keyword_and_embedding(session, query, params)
    qvec = to_pgvector(vector)

    started = time.perf_counter()
    monitor.emit("rag", "vector_search", "running")
    vector_rows = (await session.execute(VECTOR_LEG, {**params, "qvec": qvec})).mappings().all()
    monitor.emit("rag", "vector_search", "done", ms=_ms(started), result="continue", detail={
        "k": len(vector_rows),
        "top": [{"rank": i, "cosine": round(float(r["similarity"]), 4)}
                for i, r in enumerate(vector_rows[:MONITOR_TOP], start=1)]})

    started = time.perf_counter()
    monitor.emit("rag", "rrf_fusion", "running")
    scores: dict[uuid.UUID, float] = {}
    rows: dict[uuid.UUID, dict] = {}
    for leg in (vector_rows, keyword_rows):
        for position, row in enumerate(leg, start=1):
            scores[row["chunk_id"]] = scores.get(row["chunk_id"], 0.0) + 1.0 / (RRF_K + position)
            rows[row["chunk_id"]] = {**rows.get(row["chunk_id"], {}), **dict(row)}

    best = sorted(scores, key=scores.get, reverse=True)[:k]
    missing = [cid for cid in best if "similarity" not in rows[cid]]     # found only by the keyword leg
    if missing:
        found = (await session.execute(SIMILARITY_OF, {"qvec": qvec, "ids": missing})).mappings().all()
        for row in found:
            rows[row["chunk_id"]]["similarity"] = row["similarity"]
    result = [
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
    if monitor.is_enabled():
        await _emit_fusion(session, result, vector_rows, keyword_rows, len(scores), _ms(started))
    return result


async def _emit_fusion(session, result: list[Chunk], vector_rows, keyword_rows, unique: int, ms: int) -> None:
    """Only while the monitor is on. A failure here never changes the search (savepoint, then ignored)."""
    try:
        vector_rank = {r["chunk_id"]: i for i, r in enumerate(vector_rows, start=1)}
        keyword_rank = {r["chunk_id"]: i for i, r in enumerate(keyword_rows, start=1)}
        cosine = {r["chunk_id"]: round(float(r["similarity"]), 4) for r in vector_rows}
        async with session.begin_nested():
            access = {row["document_id"]: list(row["roles"]) for row in (await session.execute(
                ACCESS_OF, {"ids": list({c.document_id for c in result})})).mappings().all()}
        monitor.emit("rag", "rrf_fusion", "done", ms=ms, result="continue", detail={
            "unique": unique, "k_const": RRF_K,
            "rows": [{"title": c.title, "section": c.section_title, "vector_rank": vector_rank.get(c.chunk_id),
                      "vector_cosine": cosine.get(c.chunk_id), "keyword_rank": keyword_rank.get(c.chunk_id),
                      "rrf": c.rank, "access_roles": access.get(c.document_id, [])} for c in result]})
    except Exception as error:
        log.debug("pipeline_monitor_skipped", extra={"error_type": type(error).__name__})
        monitor.emit("rag", "rrf_fusion", "done", ms=ms, result="continue", detail={"unique": unique})
