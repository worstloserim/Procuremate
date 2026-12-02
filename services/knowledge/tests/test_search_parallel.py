"""P5 (owner decision 2 Dec, option b): the keyword SQL runs while Ollama embeds the question.
These tests prove, on the real PostgreSQL (rolled back), that results, ranks, similarities and tie order are the
same as the sequential search used before P5 (copied below as it was), that only one query runs on the session at a
time, that an embedding failure behaves as before, and what the monitor sends (never chunk text)."""
import asyncio
import hashlib
import json
import math
import time
import uuid

import pytest
import pytest_asyncio
from ff_observability import pipeline_events
from ff_observability.request_id import set_request_id
from sqlalchemy import text

from app.ingestion.embedder import EmbeddingUnavailable, to_pgvector
from app.services import search_service as S

DIM = 768

# ---------------------------------------------------------------- the search as it was before P5 (unchanged copy)
_OLD_COMMON = """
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
OLD_VECTOR = text(_OLD_COMMON + " ORDER BY c.embedding <=> CAST(CAST(:qvec AS text) AS vector) LIMIT :n")
OLD_KEYWORD = text(_OLD_COMMON + " AND c.content_tsv @@ websearch_to_tsquery('english', :q)"
                   + " ORDER BY ts_rank_cd(c.content_tsv, websearch_to_tsquery('english', :q)) DESC LIMIT :n")


async def old_search(session, query, roles, k, candidates):
    if not roles:
        return []
    qvec = to_pgvector(await S.embedder.embed_query(query))
    params = {"qvec": qvec, "roles": roles, "n": candidates, "q": query}
    vector_rows = (await session.execute(OLD_VECTOR, params)).mappings().all()
    keyword_rows = (await session.execute(OLD_KEYWORD, params)).mappings().all()
    scores, rows = {}, {}
    for leg in (vector_rows, keyword_rows):
        for position, row in enumerate(leg, start=1):
            scores[row["chunk_id"]] = scores.get(row["chunk_id"], 0.0) + 1.0 / (S.RRF_K + position)
            rows[row["chunk_id"]] = dict(row)
    best = sorted(scores, key=scores.get, reverse=True)[:k]
    return [S.Chunk(chunk_id=cid, document_id=rows[cid]["document_id"], version_id=rows[cid]["version_id"],
                    version=rows[cid]["version_number"], title=rows[cid]["title"],
                    section_title=rows[cid]["section_title"], page_number=rows[cid]["page_number"],
                    content=rows[cid]["content"], similarity=round(float(rows[cid]["similarity"]), 4),
                    rank=round(scores[cid], 6)) for cid in best]


# ---------------------------------------------------------------- test data
def unit(angle: float, axis: int = 1) -> list[float]:
    """A unit vector at `angle` from the query vector (axis 0), turned towards `axis`."""
    v = [0.0] * DIM
    v[0], v[axis] = math.cos(angle), math.sin(angle)
    return v


QUERY_VECTOR = unit(0.0)
CHUNKS = [   # (content, angle, axis): two identical texts (keyword tie), one vector-only, keyword-only ones
    ("Hotel limit in metro cities is Rs 6500 per night.", 0.10, 1),
    ("Hotel limit in metro cities is Rs 6500 per night.", 0.10, 2),
    ("Hotel allowance rules for travel.", 0.30, 1),
    ("Parking rules at the office.", 0.15, 3),
    ("Daily allowance for travel.", 1.20, 1),
    ("Hotel booking process and hotel limit approvals.", 1.40, 1),
    ("Hotel hotel limit limit.", 1.50, 4),
    ("Hotel limit for interns.", 0.12, 5),
]


async def add_document(session, title: str, roles: list[str], chunks: list[tuple]) -> uuid.UUID:
    doc, ver, who = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await session.execute(text("INSERT INTO documents (id, title, status, created_by) VALUES (:d, :t, 'active', :u)"),
                          {"d": doc, "t": title, "u": who})
    await session.execute(text(
        "INSERT INTO document_versions (id, document_id, version_number, original_filename, file_type, storage_key, "
        "file_sha256, file_size_bytes, status, uploaded_by) VALUES (:v, :d, 1, 'p5.txt', 'txt', 'p5/test', :sha, 1, "
        "'ready', :u)"), {"v": ver, "d": doc, "sha": hashlib.sha256(title.encode()).hexdigest(), "u": who})
    await session.execute(text("UPDATE documents SET current_version_id = :v WHERE id = :d"), {"v": ver, "d": doc})
    for role in roles:
        await session.execute(text("INSERT INTO document_access (document_id, role_key) VALUES (:d, :r)"),
                              {"d": doc, "r": role})
    for i, (content, angle, axis) in enumerate(chunks):
        await session.execute(text(
            "INSERT INTO document_chunks (document_id, version_id, chunk_index, section_title, content, embedding) "
            "VALUES (:d, :v, :i, :s, :c, CAST(CAST(:e AS text) AS vector))"),
            {"d": doc, "v": ver, "i": i, "s": f"Section {i + 1}", "c": content, "e": to_pgvector(unit(angle, axis))})
    return doc


@pytest_asyncio.fixture
async def world(session, monkeypatch):
    role, other = "p5test_" + uuid.uuid4().hex[:12], "p5other_" + uuid.uuid4().hex[:12]
    await add_document(session, "P5 Travel policy", [role], CHUNKS)
    await add_document(session, "P5 Board policy", [other], [("Hotel limit for the board.", 0.05, 6)])
    await add_document(session, "P5 Shared policy", [role, other], [("Shared hotel limit note.", 0.20, 7)])
    await session.flush()

    async def fake_embed(question, step_name="embed_query"):
        await asyncio.sleep(0.05)
        return list(QUERY_VECTOR)
    monkeypatch.setattr(S.embedder, "embed_query", fake_embed)
    return role, other


def dump(chunks):
    return [c.model_dump(mode="json") for c in chunks]


# ---------------------------------------------------------------- identical results
@pytest.mark.asyncio
@pytest.mark.parametrize("query,k,candidates", [
    ("hotel limit", 6, 30), ("hotel limit", 3, 30), ("hotel limit", 10, 4), ("parking", 5, 30),
    ("allowance travel", 6, 30), ("words that match nothing", 6, 30),
])
async def test_results_ranks_and_tie_order_match_the_sequential_search(session, world, query, k, candidates):
    role, other = world
    for roles in ([role], [other], [role, other]):
        before = dump(await old_search(session, query, roles, k, candidates))
        after = dump(await S.search(session, query, roles, k, candidates))
        assert after == before, (query, roles)
    assert before                                       # the data really is found


@pytest.mark.asyncio
async def test_keyword_only_chunks_keep_the_same_similarity(session, world):
    role, _ = world
    after = {c.content: c.similarity for c in await S.search(session, "hotel booking process", [role], 10, 2)}
    before = {c.content: c.similarity for c in await old_search(session, "hotel booking process", [role], 10, 2)}
    assert after == before and "Hotel booking process and hotel limit approvals." in after


@pytest.mark.asyncio
async def test_no_role_still_means_no_documents(session, world):
    assert await S.search(session, "hotel limit", [], 6, 30) == []


# ---------------------------------------------------------------- how it runs
@pytest.mark.asyncio
async def test_keyword_sql_runs_while_the_embedding_runs_and_never_two_queries_at_once(session, world, monkeypatch):
    role, _ = world
    marks, running, most = {}, 0, 0
    real_execute = session.execute

    async def counting_execute(*args, **kwargs):
        nonlocal running, most
        running += 1
        most = max(most, running)
        marks.setdefault("first_sql_start", time.perf_counter())
        try:
            return await real_execute(*args, **kwargs)
        finally:
            running -= 1

    async def slow_embed(question, step_name="embed_query"):
        marks["embed_start"] = time.perf_counter()
        await asyncio.sleep(0.3)
        marks["embed_end"] = time.perf_counter()
        return list(QUERY_VECTOR)

    monkeypatch.setattr(session, "execute", counting_execute)
    monkeypatch.setattr(S.embedder, "embed_query", slow_embed)
    await S.search(session, "hotel limit", [role], 6, 30)
    assert marks["first_sql_start"] < marks["embed_end"]          # the keyword SQL did not wait for Ollama
    assert most == 1                                                # one query at a time on the session


@pytest.mark.asyncio
async def test_an_embedding_failure_is_the_same_error_as_before(session, world, monkeypatch):
    role, _ = world

    async def down(question, step_name="embed_query"):
        raise EmbeddingUnavailable("ConnectError")
    monkeypatch.setattr(S.embedder, "embed_query", down)
    with pytest.raises(EmbeddingUnavailable):
        await old_search(session, "hotel limit", [role], 6, 30)
    with pytest.raises(EmbeddingUnavailable):
        await S.search(session, "hotel limit", [role], 6, 30)


@pytest.mark.asyncio
async def test_the_embedding_error_wins_even_when_the_keyword_sql_also_fails(session, world, monkeypatch):
    role, _ = world

    async def down(question, step_name="embed_query"):
        await asyncio.sleep(0.05)
        raise EmbeddingUnavailable("ConnectError")
    monkeypatch.setattr(S.embedder, "embed_query", down)
    monkeypatch.setattr(S, "KEYWORD_LEG", text("SELECT no_such_column FROM document_chunks"))
    with pytest.raises(EmbeddingUnavailable):
        await S.search(session, "hotel limit", [role], 6, 30)


# ---------------------------------------------------------------- monitor events
@pytest.mark.asyncio
async def test_the_monitor_gets_ranks_scores_and_access_roles_but_never_text(session, world):
    role, other = world
    set_request_id("run-k")
    events = pipeline_events.capture("knowledge")
    try:
        result = await S.search(session, "hotel limit", [role], 6, 30)
    finally:
        pipeline_events.reset()
        set_request_id("-")
    done = [e["step"] for e in events if e["state"] == "done"]
    assert done[0] == "question" and set(done[1:3]) == {"embed_query", "keyword_search"}
    assert done[3:] == ["vector_search", "rrf_fusion"]
    assert {e["graph"] for e in events} == {"rag"} and {e["run_id"] for e in events} == {"run-k"}
    by = {e["step"]: e["detail"] for e in events if e["state"] == "done"}
    assert by["question"] == {"chars": len("hotel limit")}
    assert by["embed_query"]["dim"] == DIM
    assert by["keyword_search"]["hits"] >= 5
    assert by["vector_search"]["top"][0]["rank"] == 1
    rows = by["rrf_fusion"]["rows"]
    assert len(rows) == len(result) and by["rrf_fusion"]["k_const"] == 60
    assert [r["rrf"] for r in rows] == [c.rank for c in result]
    shared = next(r for r in rows if r["title"] == "P5 Shared policy")
    assert shared["access_roles"] == sorted([role, other])
    text_sent = json.dumps(events)
    for c in result:
        assert c.content not in text_sent
    assert "hotel limit" not in text_sent.lower()


@pytest.mark.asyncio
async def test_off_runs_no_extra_query(session, world, monkeypatch):
    role, _ = world
    pipeline_events.reset()
    seen = []
    real_execute = session.execute

    async def spy(statement, *args, **kwargs):
        seen.append(str(statement))
        return await real_execute(statement, *args, **kwargs)
    monkeypatch.setattr(session, "execute", spy)
    await S.search(session, "hotel limit", [role], 6, 30)
    assert not any("document_access WHERE document_id = ANY" in s for s in seen)
