"""Exact embedding tokens in Knowledge: Ollama's prompt_eval_count, NULL when missing, failed calls,
the background ingestion context, and Knowledge's own /admin/usage totals. No Ollama is called."""
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import usage
from app.ingestion import worker
from app.ingestion.embedder import EmbeddingUnavailable, Embedder, embed_usage
from app.main import app
from app.models import LlmUsage
from app.usage import Usage


class FakeOllama:
    def __init__(self, count=None, fail=False):
        self.count, self.fail, self.calls = count, fail, 0

    async def embed(self, model, texts):
        self.calls += 1
        if self.fail:
            raise ConnectionError("ollama down")
        reply = {"embeddings": [[0.0] * 768 for _ in texts]}
        if self.count is not None:
            reply["prompt_eval_count"] = self.count
        return reply


@asynccontextmanager
async def collect(rows: list, user_id=None):
    @asynccontextmanager
    async def fake_factory():
        async def commit():
            return None
        yield SimpleNamespace(add_all=rows.extend, commit=commit)

    async with usage.context(user_id or uuid.uuid4(), "employee", "req-k", session_factory=fake_factory):
        yield


def test_embed_usage_is_exact_or_null():
    assert embed_usage({"embeddings": [], "prompt_eval_count": 19}) == Usage(19, 0, 19, None)
    assert embed_usage({"embeddings": []}) == Usage(None, None, None, None)


@pytest.mark.asyncio
async def test_query_embedding_writes_one_row_with_ollama_tokens_and_zero_cost():
    rows = []
    async with collect(rows):
        vector = await Embedder(client=FakeOllama(count=9)).embed_query("hotel limit?")
    assert len(vector) == 768
    row = rows[0]
    assert (row.service, row.step, row.provider, row.model) == ("knowledge", "embed_query", "ollama", "nomic-embed-text")
    assert (row.prompt_tokens, row.completion_tokens, row.total_tokens, row.success) == (9, 0, 9, True)
    assert row.cost_inr == Decimal("0.0") and row.request_id == "req-k"


@pytest.mark.asyncio
async def test_each_document_batch_is_one_row(monkeypatch):
    embedder = Embedder(client=FakeOllama(count=50))
    monkeypatch.setattr(embedder, "_batch", 2)
    rows = []
    async with collect(rows):
        vectors = await embedder.embed_documents(["a", "b", "c"])
    assert len(vectors) == 3
    assert [(r.step, r.prompt_tokens) for r in rows] == [("embed_document", 50), ("embed_document", 50)]


@pytest.mark.asyncio
async def test_missing_usage_is_null_and_a_failed_call_is_recorded():
    rows = []
    async with collect(rows):
        await Embedder(client=FakeOllama(count=None)).embed_query("x")
        with pytest.raises(EmbeddingUnavailable):
            await Embedder(client=FakeOllama(fail=True)).embed_query("x")
    missing, failed = rows
    assert (missing.prompt_tokens, missing.cost_inr, missing.success) == (None, None, True)
    assert (failed.success, failed.prompt_tokens) == (False, None)


@pytest.mark.asyncio
async def test_background_ingestion_has_its_own_context_and_session(monkeypatch):
    written = []

    async def fake_write(rows, factory):
        written.append(list(rows))

    async def fake_ingest(version_id, store):
        usage.record("ollama", "nomic-embed-text", Usage(120, 0, 120, None), success=True, latency_ms=3,
                     step_name="embed_document")

    monkeypatch.setattr(usage, "_write", fake_write)
    monkeypatch.setattr(worker, "_ingest", fake_ingest)
    await worker.ingest(uuid.uuid4(), store=None, request_id="upload-req")  # unknown version: uploader NULL
    assert len(written) == 1 and written[0][0].request_id == "upload-req"
    assert written[0][0].step == "embed_document" and written[0][0].prompt_tokens == 120


@pytest.mark.asyncio
async def test_knowledge_usage_report_totals(session):
    when = datetime(2001, 2, 1, 9, tzinfo=timezone.utc)
    session.add_all([
        LlmUsage(service="knowledge", step="embed_document", provider="ollama", model="nomic-embed-text",
                 prompt_tokens=400, completion_tokens=0, total_tokens=400, success=True,
                 cost_inr=Decimal("0"), created_at=when),
        LlmUsage(service="knowledge", step="embed_query", provider="ollama", model="nomic-embed-text",
                 prompt_tokens=12, completion_tokens=0, total_tokens=12, success=True,
                 cost_inr=Decimal("0"), created_at=when),
    ])
    await session.flush()
    report = await usage.report(session, date(2001, 2, 1), date(2001, 2, 1))
    assert report["service"] == "knowledge"
    assert (report["totals"]["calls"], report["totals"]["total_tokens"], report["totals"]["cost_inr"]) == (2, 412, 0)
    assert {s["step"] for s in report["by_step"]} == {"embed_document", "embed_query"}


def test_knowledge_admin_usage_needs_a_token():
    with TestClient(app) as client:
        assert client.get("/admin/usage").status_code == 401
