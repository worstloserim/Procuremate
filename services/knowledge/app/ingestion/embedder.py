"""Embeddings from Ollama (nomic-embed-text). The task prefixes live only here (design).

Calls the ollama client's embed() directly: the same request LangChain's OllamaEmbeddings sends,
but its reply also has prompt_eval_count, the exact tokens Ollama used. One llm_usage row per call
(a batch of up to EMBED_BATCH_SIZE texts is one call).
"""
import time

from ollama import AsyncClient

from app import usage
from app.settings import get_settings
from app.usage import Usage


class EmbeddingUnavailable(Exception):
    """Ollama did not answer or returned something unexpected."""


def embed_usage(response) -> Usage:
    """Ollama /api/embed: prompt_eval_count if returned, else NULL. Embeddings have no output tokens."""
    count = getattr(response, "prompt_eval_count", None)
    if count is None and isinstance(response, dict):
        count = response.get("prompt_eval_count")
    return Usage(count, 0 if count is not None else None, count, None)


class Embedder:
    def __init__(self, client: AsyncClient | None = None) -> None:
        s = get_settings()
        self._model_name = s.embed_model
        self._client = client or AsyncClient(host=s.ollama_url)
        self._dim = s.embed_dim
        self._batch = s.embed_batch_size

    def _check(self, vectors: list[list[float]]) -> list[list[float]]:
        if any(len(v) != self._dim for v in vectors):
            raise EmbeddingUnavailable(f"expected {self._dim} numbers per embedding")
        return vectors

    async def _embed(self, texts: list[str], step_name: str) -> list[list[float]]:
        start = time.perf_counter()
        try:
            response = await self._client.embed(self._model_name, texts)
        except Exception:
            usage.record("ollama", self._model_name, Usage(), success=False,
                         latency_ms=round((time.perf_counter() - start) * 1000), step_name=step_name)
            raise
        usage.record("ollama", self._model_name, embed_usage(response), success=True,
                     latency_ms=round((time.perf_counter() - start) * 1000), step_name=step_name)
        return [list(v) for v in response["embeddings"]]

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        try:
            for start in range(0, len(texts), self._batch):
                batch = ["search_document: " + t for t in texts[start : start + self._batch]]
                vectors.extend(await self._embed(batch, "embed_document"))
        except EmbeddingUnavailable:
            raise
        except Exception as error:
            raise EmbeddingUnavailable(str(type(error).__name__)) from error
        return self._check(vectors)

    async def embed_query(self, question: str, step_name: str = "embed_query") -> list[float]:
        try:
            vector = (await self._embed(["search_query: " + question], step_name))[0]
        except Exception as error:
            raise EmbeddingUnavailable(str(type(error).__name__)) from error
        return self._check([vector])[0]

    async def ping(self) -> None:
        # readiness check: counted in metrics (step health_check), no llm_usage row (no usage context)
        await self.embed_query("ping", step_name="health_check")


def to_pgvector(vector: list[float]) -> str:
    """pgvector's text form: '[0.1,0.2,...]'. Sent as text and cast in SQL."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


embedder = Embedder()
