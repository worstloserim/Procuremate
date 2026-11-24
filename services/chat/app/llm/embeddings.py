"""Question and summary embeddings for memory (Ollama nomic-embed-text, same model as Knowledge).

Calls the ollama client's embed() directly: the same request LangChain's OllamaEmbeddings sends,
but its reply also has prompt_eval_count, the exact tokens Ollama used (stored in llm_usage).
"""
import time

from ollama import AsyncClient

from app.llm import usage
from app.llm.usage import Usage
from app.settings import get_settings


def to_pgvector(vector: list[float]) -> str:
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


def embed_usage(response) -> Usage:
    """Ollama /api/embed: prompt_eval_count if returned, else NULL. Embeddings have no output tokens."""
    count = getattr(response, "prompt_eval_count", None)
    if count is None and isinstance(response, dict):
        count = response.get("prompt_eval_count")
    return Usage(count, 0 if count is not None else None, count, None)


class MemoryEmbedder:
    def __init__(self, client: AsyncClient | None = None) -> None:
        s = get_settings()
        self._model = s.embed_model
        self._client = client or AsyncClient(host=s.ollama_url)

    async def _embed(self, text: str, step_name: str) -> list[float]:
        start = time.perf_counter()
        try:
            response = await self._client.embed(self._model, [text])
        except Exception:
            usage.record("ollama", self._model, Usage(), success=False,
                         latency_ms=round((time.perf_counter() - start) * 1000), step_name=step_name)
            raise
        usage.record("ollama", self._model, embed_usage(response), success=True,
                     latency_ms=round((time.perf_counter() - start) * 1000), step_name=step_name)
        return list(response["embeddings"][0])

    async def query(self, text: str) -> list[float]:
        return await self._embed("search_query: " + text, "memory_embed")

    async def document(self, text: str) -> list[float]:
        return await self._embed("search_document: " + text, "summary_embed")
