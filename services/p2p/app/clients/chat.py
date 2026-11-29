"""P2P -> Chat POST /internal/llm/json (Batch P2.2, owner decision B1, 27 Nov).

The quote reader's only way to a model: Chat's provider runs the middleware chain (input guard, PII masking,
fallback, token log), so P2P has no model client of its own (docs/P2P_DESIGN.md section 10).
The proof is the shared INTERNAL_SERVICE_KEY (X-Service-Key); the request id goes along (rule 9).

  ChatBlocked       the input guard stopped the vendor text (e.g. "ignore previous instructions"): no model call
  ChatUnavailable   Chat or every model is down, or the answer was not JSON: the worker tries again later
"""
import httpx
from ff_observability.request_id import get_request_id

from app.settings import get_settings


class ChatBlocked(Exception):
    """reason: PROMPT_INJECTION, SECRET_IN_INPUT, TOO_LONG ..."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ChatUnavailable(Exception):
    pass


class ChatClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        s = get_settings()
        self._base, self._timeout, self._transport = s.chat_url, s.chat_timeout_s, transport
        self._key = s.internal_service_key.get_secret_value()

    def _headers(self) -> dict:
        headers = {"X-Service-Key": self._key}
        if get_request_id() != "-":
            headers["X-Request-ID"] = get_request_id()
        return headers

    async def llm_json(self, *, step: str, messages: list[dict], untrusted_text: str, max_tokens: int = 800,
                       context: dict | None = None) -> dict:
        """{text, json, model, input_tokens, output_tokens, latency_ms}. context (C4): facts as data, only for
        Chat's CONTEXT_STEPS (p2p_quote_explain); the reader steps never send it."""
        body = {"step": step, "messages": messages, "untrusted_text": untrusted_text, "max_tokens": max_tokens}
        if context is not None:
            body["context"] = context
        try:
            async with httpx.AsyncClient(base_url=self._base, timeout=self._timeout,
                                         transport=self._transport) as client:
                response = await client.post("/internal/llm/json", json=body, headers=self._headers())
        except httpx.HTTPError as error:
            raise ChatUnavailable(type(error).__name__) from error
        if response.status_code == 200:
            return response.json()
        code = None
        try:
            payload = response.json()
            code, message = payload.get("code"), payload.get("message")
        except ValueError:
            message = None
        if response.status_code == 422 and code == "input_blocked":
            raise ChatBlocked(message or "blocked")
        raise ChatUnavailable(f"status {response.status_code} {code or ''}".strip())
