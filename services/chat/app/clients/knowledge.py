"""Calls to the Knowledge service, always with the employee's own token (design)."""
import httpx
from ff_observability.request_id import get_request_id

from app.settings import get_settings


class KnowledgeUnavailable(Exception):
    pass


class KnowledgeClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        s = get_settings()
        self._base = s.knowledge_url
        self._timeout = s.knowledge_timeout_s
        self._transport = transport

    def _headers(self, token: str) -> dict:
        headers = {"Authorization": f"Bearer {token}"}
        request_id = get_request_id()
        if request_id != "-":
            headers["X-Request-ID"] = request_id  # one ticket number across services
        return headers

    async def _post(self, path: str, token: str, body) -> dict:
        try:
            async with httpx.AsyncClient(
                base_url=self._base, timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(path, json=body, headers=self._headers(token))
        except httpx.HTTPError as error:
            raise KnowledgeUnavailable(type(error).__name__) from error
        if response.status_code >= 500 or response.status_code in (401, 403):
            raise KnowledgeUnavailable(f"status {response.status_code}")
        response.raise_for_status()
        return response.json()

    async def search(self, token: str, query: str, k: int) -> list[dict]:
        return (await self._post("/search", token, {"query": query, "k": k}))["chunks"]

    async def usage(self, token: str, start, end, *, all_time: bool = False) -> dict | None:
        """Knowledge's own /admin/usage (embedding tokens). Any problem -> None ("unavailable")."""
        try:
            async with httpx.AsyncClient(
                base_url=self._base, timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.get("/admin/usage", headers=self._headers(token),
                                            params={"all": "true"} if all_time else
                                            {"from": start.isoformat(), "to": end.isoformat()})
            response.raise_for_status()
            return response.json()
        except Exception:
            return None

    async def citations_valid(self, token: str, citations: list[dict]) -> bool:
        body = [{"document_id": c["document_id"], "version_id": c["version_id"]} for c in citations]
        return (await self._post("/citations/validate", token, body))["valid"]
