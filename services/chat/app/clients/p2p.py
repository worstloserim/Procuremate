"""Calls to the P2P service for the Request agent (docs/P2P_DESIGN.md sections 4, 8, 10; Batch P1.5).

Chat calls P2P directly on P2P_URL: the gateway blocks /internal. Every call carries the employee's OWN token
(P2P takes the requester from it, never from the body) and X-Request-ID. /internal calls also carry the shared
INTERNAL_SERVICE_KEY (X-Service-Key), so only Chat can raise a purchase request.

  P2PRefused     P2P said no with a reason (4xx): the bot shows P2P's own message
  P2PUnavailable P2P down, 5xx, timeout, or an unexpected answer: the bot says "try again later"
"""
import httpx
from ff_observability.request_id import get_request_id

from app.settings import get_settings


class P2PUnavailable(Exception):
    pass


class P2PRefused(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(code)
        self.status, self.code, self.message, self.details = status, code, message, details or {}


class P2PClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        s = get_settings()
        self._base, self._timeout, self._transport = s.p2p_url, s.p2p_timeout_s, transport
        self._key = s.internal_service_key.get_secret_value()

    def _headers(self, token: str, internal: bool) -> dict:
        headers = {"Authorization": f"Bearer {token}"}
        if internal:
            headers["X-Service-Key"] = self._key
        if get_request_id() != "-":
            headers["X-Request-ID"] = get_request_id()
        return headers

    async def _call(self, token: str, method: str, path: str, *, body: dict | None = None,
                    params: dict | None = None) -> dict:
        internal = path.startswith("/internal/")
        try:
            async with httpx.AsyncClient(base_url=self._base, timeout=self._timeout,
                                         transport=self._transport) as client:
                response = await client.request(method, path, json=body, params=params,
                                                headers=self._headers(token, internal))
        except httpx.HTTPError as error:
            raise P2PUnavailable(type(error).__name__) from error
        # 5xx (also 503 identity_unavailable), 401 (bad token) and 403 forbidden (wrong service key) are not
        # the employee's fault: "try again later". Other 4xx are answers about the request itself.
        if response.status_code >= 500 or response.status_code == 401:
            raise P2PUnavailable(f"status {response.status_code}")
        try:
            data = response.json()
        except ValueError as error:
            raise P2PUnavailable("not json") from error
        if response.status_code >= 400:
            code = data.get("code") if isinstance(data, dict) else None
            if response.status_code == 403 and code in (None, "forbidden"):
                raise P2PUnavailable("status 403")
            raise P2PRefused(response.status_code, code or "refused",
                             (data.get("message") if isinstance(data, dict) else None) or "Not allowed.",
                             data.get("details") if isinstance(data, dict) else None)
        return data

    # ---------- Request agent (/internal: service key + token) ----------
    async def search_items(self, token: str, q: str) -> list[dict]:
        return (await self._call(token, "GET", "/internal/items/search", params={"q": q}))["items"]

    async def estimate(self, token: str, *, request_id: str, item_code: str, quantity: str, need_by: str,
                       delivery_location: str | None) -> dict:
        body = {"request_id": request_id, "item_code": item_code, "quantity": quantity, "need_by": need_by}
        if delivery_location:
            body["delivery_location"] = delivery_location
        return await self._call(token, "POST", "/internal/requests/estimate", body=body)

    async def start_sourcing(self, token: str, *, request_id: str, item_name: str, specification: str | None,
                             quantity: str, need_by: str, delivery_location: str | None) -> dict:
        """P1.7: an item that is not in the catalogue (no estimate)."""
        body = {"request_id": request_id, "item_name": item_name, "quantity": quantity, "need_by": need_by,
                "specification": specification or None}
        if delivery_location:
            body["delivery_location"] = delivery_location
        return await self._call(token, "POST", "/internal/requests/sourcing", body=body)

    async def codes(self, token: str, requisition_id: str, project_code: str, task_code: str) -> dict:
        return await self._call(token, "POST", f"/internal/requests/{requisition_id}/codes",
                                body={"project_code": project_code, "task_code": task_code})

    async def change_delivery(self, token: str, requisition_id: str, delivery_location: str) -> dict:
        """New delivery address until the ticket is raised (P2P answers 409 already_submitted after that)."""
        return await self._call(token, "PATCH", f"/internal/requests/{requisition_id}/delivery",
                                body={"delivery_location": delivery_location})

    async def confirm(self, token: str, requisition_id: str) -> dict:
        return await self._call(token, "POST", f"/internal/requests/{requisition_id}/confirm")

    # ---------- the employee's own views (token only) ----------
    async def my_projects(self, token: str) -> list[dict]:
        return (await self._call(token, "GET", "/my/projects"))["projects"]

    async def my_tickets(self, token: str) -> list[dict]:
        return (await self._call(token, "GET", "/my/tickets"))["tickets"]

    async def confirm_cost(self, token: str, ticket_number: str) -> dict:
        """P1.7: the requester sends procurement's cost for partner approval."""
        return await self._call(token, "POST", f"/my/tickets/{ticket_number}/confirm-cost")

    async def cancel_ticket(self, token: str, ticket_number: str) -> dict:
        """P1.7: the requester cancels a sourcing request before it goes for approval."""
        return await self._call(token, "POST", f"/my/tickets/{ticket_number}/cancel")
