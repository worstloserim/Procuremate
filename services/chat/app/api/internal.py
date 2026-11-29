"""Service-only model call for P2P (Batch P2.2; docs/P2P_DESIGN.md section 10; owner decision B1, 27 Nov).

  POST /internal/llm/json   P2P's quote reader sends its prompt here, so ChatGroq / ChatOllama are still called
                            only through app/llm/provider.py: one fallback chain, one token log (llm_usage).

Limits (owner decision B1):
  - X-Service-Key only (the shared INTERNAL_SERVICE_KEY). No user token: the P2P worker has none.
  - step must be in ALLOWED_STEPS (p2p_quote_read, P2.5: p2p_po_date_read, P3.1: p2p_invoice_read); the step also
    picks the model tier.
  - at most LLM_JSON_MAX_CHARS characters of message text.
  - the answer must be one JSON object, otherwise 502.
  - the gateway blocks /internal (docker/nginx/default.conf), so only containers on the same network reach it.

untrusted_text is the vendor's text. It must be inside one user message word for word, because the provider's
input guard checks it (injection and secret rules) and masks its PII before the model sees it.
"""
import hmac
import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, Header
from ff_observability.request_id import get_request_id
from pydantic import BaseModel, ConfigDict, Field

from app.api.errors import error_response
from app.core import wiring
from app.llm import usage
from app.llm.provider import AllModelsFailed, ContextTooLarge, InputBlocked
from app.settings import get_settings

log = logging.getLogger("chat.internal")
router = APIRouter(prefix="/internal/llm", tags=["internal"])

# step -> model tier. P2P_DESIGN section 10: the heavy model (120b) reads quotes and invoices.
# P2.5 (owner decision Q12, 28 Nov): the vendor's delivery date in a PO reply is one simple field -> light model.
# P3.1 (28 Nov): the vendor's invoice (several fields and lines) -> heavy model, like quotes.
ALLOWED_STEPS = {"p2p_quote_read": "heavy", "p2p_po_date_read": "light", "p2p_invoice_read": "heavy",
                 "p2p_quote_explain": "light"}     # C4: 2-3 sentences for the agent about the recommendation
# C4: steps that may send a facts block. The READER steps (quote, PO date, invoice) never do: they read only the
# vendor's document, and history must not bias what they read (P2P_DESIGN section 10).
CONTEXT_STEPS = {"p2p_quote_explain"}
SERVICE_ROLE = "service:p2p"   # llm_usage.role for these rows (no employee behind a worker call)


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "user"]
    content: str = Field(min_length=1)


class JsonCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    step: str = Field(min_length=1, max_length=50)
    messages: list[Message] = Field(min_length=1, max_length=4)
    untrusted_text: str = Field(min_length=1)
    max_tokens: int = Field(default=800, ge=50, le=2000)
    context: dict | None = None     # C4: facts as data, only for CONTEXT_STEPS


class ServiceKeyError(Exception):
    pass


def service_only(x_service_key: str | None = Header(default=None)) -> None:
    expected = get_settings().internal_service_key.get_secret_value()
    if not x_service_key or not expected or not hmac.compare_digest(x_service_key, expected):
        raise ServiceKeyError()


@router.post("/json")
async def llm_json(body: JsonCall, _: None = Depends(service_only)):
    settings = get_settings()
    if body.step not in ALLOWED_STEPS:
        return error_response(422, "step_not_allowed", f"Step {body.step} is not allowed here.")
    size = sum(len(m.content) for m in body.messages)
    if size > settings.llm_json_max_chars:
        return error_response(413, "too_large", f"At most {settings.llm_json_max_chars} characters.")
    if body.context is not None and body.step not in CONTEXT_STEPS:
        return error_response(422, "context_not_allowed", f"Step {body.step} cannot send a context block.")
    if not any(m.role == "user" and body.untrusted_text in m.content for m in body.messages):
        return error_response(422, "untrusted_text_missing", "untrusted_text must be inside a user message.")

    messages = [m.model_dump() for m in body.messages]
    async with usage.context(None, SERVICE_ROLE, get_request_id()):
        with usage.step(body.step):
            try:
                result = await wiring.llm.complete(
                    messages, tier=ALLOWED_STEPS[body.step], json_mode=True, max_tokens=body.max_tokens,
                    user_input=body.untrusted_text, guard_max_chars=settings.llm_json_max_chars,
                    context=body.context)
            except ContextTooLarge:
                return error_response(413, "context_too_large",
                                      f"The context block is over {settings.llm_context_max_chars} characters.")
            except InputBlocked as blocked:      # the guard stopped it: no model was called
                reason = str(blocked) or "blocked"
                log.info("llm_json_blocked", extra={"step": body.step, "reason": reason})
                return error_response(422, "input_blocked", reason)
            except AllModelsFailed:
                log.warning("llm_json_unavailable", extra={"step": body.step})
                return error_response(503, "llm_unavailable", "No model answered.")
    try:
        parsed = json.loads(result.text)
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        log.warning("llm_json_not_json", extra={"step": body.step, "model": result.model})
        return error_response(502, "not_json", "The model did not answer with one JSON object.")
    log.info("llm_json_answered", extra={"step": body.step, "model": result.model, "chars": size})
    return {"text": result.text, "json": parsed, "model": result.model, "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens, "latency_ms": result.latency_ms}


def add_service_key_handler(app) -> None:
    @app.exception_handler(ServiceKeyError)
    async def wrong_key(request, exc):
        return error_response(403, "forbidden", "Service key missing or wrong.")
