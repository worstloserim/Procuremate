"""The employee's own profile from Identity (/users/me), always with their own token."""
import httpx
from ff_observability.request_id import get_request_id

from app.settings import get_settings


class IdentityClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base = get_settings().identity_url
        self._transport = transport

    async def me(self, token: str) -> dict | None:
        headers = {"Authorization": f"Bearer {token}"}
        if get_request_id() != "-":
            headers["X-Request-ID"] = get_request_id()
        try:
            async with httpx.AsyncClient(base_url=self._base, timeout=5, transport=self._transport) as client:
                response = await client.get("/users/me", headers=headers)
            return response.json() if response.status_code == 200 else None
        except httpx.HTTPError:
            return None
