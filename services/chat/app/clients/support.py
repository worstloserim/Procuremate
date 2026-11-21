"""Calls to the Human Support service (design: Chat creates handoffs after the employee confirms).

Demo mode without RabbitMQ: the reply is fetched with GET /handoffs/{id} when the chat is opened.
Later a RabbitMQ consumer of handoff.resolved does the same delivery.
"""
import uuid

import httpx
from ff_observability.request_id import get_request_id

from app.settings import get_settings


class SupportUnavailable(Exception):
    pass


class SupportClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        s = get_settings()
        self._base, self._timeout, self._transport = s.support_url, s.support_timeout_s, transport
        self._key = s.internal_service_key.get_secret_value()

    def _headers(self, token: str, service: bool = False) -> dict:
        headers = {"Authorization": f"Bearer {token}"}
        if service:
            headers["X-Service-Key"] = self._key
        if get_request_id() != "-":
            headers["X-Request-ID"] = get_request_id()
        return headers

    async def _call(self, method: str, path: str, headers: dict, body=None) -> httpx.Response:
        try:
            async with httpx.AsyncClient(base_url=self._base, timeout=self._timeout,
                                         transport=self._transport) as client:
                response = await client.request(method, path, json=body, headers=headers)
        except httpx.HTTPError as error:
            raise SupportUnavailable(type(error).__name__) from error
        if response.status_code >= 500 or response.status_code in (401, 403):
            raise SupportUnavailable(f"status {response.status_code}")
        return response

    async def create_handoff(self, token: str, payload: dict) -> dict:
        response = await self._call("POST", "/handoffs", self._headers(token, service=True), payload)
        if response.status_code not in (200, 201):
            raise SupportUnavailable(f"status {response.status_code}")
        return response.json()

    async def get_handoff(self, token: str, handoff_id: uuid.UUID) -> dict | None:
        response = await self._call("GET", f"/handoffs/{handoff_id}", self._headers(token))
        return response.json() if response.status_code == 200 else None
