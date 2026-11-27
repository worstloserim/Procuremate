"""Calls to Identity's internal API (docs/P2P_DESIGN.md section 3: the hierarchy lives only in Identity,
P2P reads it through the Identity API).

The proof is the shared INTERNAL_SERVICE_KEY (X-Service-Key), because the P2P worker has no user token.
Same pattern as services/chat/app/clients/support.py.

The partner check is NOT optional: if Identity cannot be reached we raise IdentityUnavailable and the
caller saves nothing (fail closed).
"""
import uuid

import httpx
from ff_observability.request_id import get_request_id

from app.settings import get_settings


class IdentityUnavailable(Exception):
    """Identity is down, timed out, or refused our key. Callers answer 503 and save nothing."""


class IdentityClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        s = get_settings()
        self._base, self._timeout, self._transport = s.identity_url, s.identity_timeout_s, transport
        self._key = s.internal_service_key.get_secret_value()

    def _headers(self) -> dict:
        headers = {"X-Service-Key": self._key}
        if get_request_id() != "-":
            headers["X-Request-ID"] = get_request_id()   # rule 9: one request id across services
        return headers

    async def _get(self, path: str) -> httpx.Response:
        try:
            async with httpx.AsyncClient(base_url=self._base, timeout=self._timeout,
                                         transport=self._transport) as client:
                response = await client.get(path, headers=self._headers())
        except httpx.HTTPError as error:
            raise IdentityUnavailable(type(error).__name__) from error
        # 403 means our key is wrong: a setup problem, not "this user is not a partner".
        if response.status_code >= 500 or response.status_code in (401, 403):
            raise IdentityUnavailable(f"status {response.status_code}")
        return response

    async def hierarchy(self, user_id: uuid.UUID) -> dict | None:
        """{user_id, full_name, email, is_active, reporting_manager, reporting_partner, is_partner,
        is_finance_agent},
        or None when Identity has no such user."""
        response = await self._get(f"/internal/users/{user_id}/hierarchy")
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise IdentityUnavailable(f"status {response.status_code}")
        return response.json()

    async def partners(self) -> list[dict]:
        """Active users with an active partner role: [{id, full_name, email}]."""
        response = await self._get("/internal/partners")
        if response.status_code != 200:
            raise IdentityUnavailable(f"status {response.status_code}")
        return response.json()["partners"]

    async def finance_agents(self) -> list[dict]:
        """Active users with an active finance_support_agent role: [{id, full_name, email}] (P1.3c)."""
        response = await self._get("/internal/finance-agents")
        if response.status_code != 200:
            raise IdentityUnavailable(f"status {response.status_code}")
        return response.json()["finance_agents"]

    async def procurement_users(self) -> list[dict]:
        """Active users with an active procurement role: [{id, full_name, email}] (P1.7)."""
        response = await self._get("/internal/procurement-users")
        if response.status_code != 200:
            raise IdentityUnavailable(f"status {response.status_code}")
        return response.json()["procurement_users"]
