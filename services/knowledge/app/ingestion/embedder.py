"""Embeddings from Ollama (nomic-embed-text). The task prefixes live only here (design)."""
from langchain_ollama import OllamaEmbeddings

from app.settings import get_settings


class EmbeddingUnavailable(Exception):
    """Ollama did not answer or returned something unexpected."""


class Embedder:
    def __init__(self) -> None:
        s = get_settings()
        self._model = OllamaEmbeddings(model=s.embed_model, base_url=s.ollama_url)
        self._dim = s.embed_dim
        self._batch = s.embed_batch_size

    def _check(self, vectors: list[list[float]]) -> list[list[float]]:
        if any(len(v) != self._dim for v in vectors):
            raise EmbeddingUnavailable(f"expected {self._dim} numbers per embedding")
        return vectors

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        try:
            for start in range(0, len(texts), self._batch):
                batch = ["search_document: " + t for t in texts[start : start + self._batch]]
                vectors.extend(await self._model.aembed_documents(batch))
        except EmbeddingUnavailable:
            raise
        except Exception as error:
            raise EmbeddingUnavailable(str(type(error).__name__)) from error
        return self._check(vectors)

    async def embed_query(self, question: str) -> list[float]:
        try:
            vector = await self._model.aembed_query("search_query: " + question)
        except Exception as error:
            raise EmbeddingUnavailable(str(type(error).__name__)) from error
        return self._check([vector])[0]

    async def ping(self) -> None:
        await self.embed_query("ping")


def to_pgvector(vector: list[float]) -> str:
    """pgvector's text form: '[0.1,0.2,...]'. Sent as text and cast in SQL."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


embedder = Embedder()
