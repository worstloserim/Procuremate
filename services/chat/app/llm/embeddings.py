"""Question and summary embeddings for memory (Ollama nomic-embed-text, same model as Knowledge)."""
from langchain_ollama import OllamaEmbeddings

from app.settings import get_settings


def to_pgvector(vector: list[float]) -> str:
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


class MemoryEmbedder:
    def __init__(self) -> None:
        s = get_settings()
        self._model = OllamaEmbeddings(model=s.embed_model, base_url=s.ollama_url)

    async def query(self, text: str) -> list[float]:
        return await self._model.aembed_query("search_query: " + text)

    async def document(self, text: str) -> list[float]:
        return (await self._model.aembed_documents(["search_document: " + text]))[0]
