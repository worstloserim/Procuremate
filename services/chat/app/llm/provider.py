"""Provider-agnostic model calls with the design's fallback chain:
light Groq model -> heavy Groq model -> local Ollama (if configured).

Every call goes through ONE middleware chain (docs/P2P_DESIGN.md section 10 "Middleware"):

  1. input guard      the employee's text (user_input) must pass the existing guard rules
  2. PII masking      the same text is masked with the existing guard's PII rules
  2b. context (C4)    an optional facts block (dict) from the caller: JSON, input-guarded, every string PII-masked,
                      capped at LLM_CONTEXT_MAX_CHARS, added as one user message <facts>...</facts> (data, never
                      instructions). Only /internal/llm/json steps in CONTEXT_STEPS may send it.
  3. retry/fallback   the existing chain of models, one attempt each, next model on failure
                      (a light-tier Groq attempt that takes longer than GROQ_LIGHT_TIMEOUT_S counts as a failure)
     for each model:
  4. model call       Groq or Ollama
  5. token+cost log   exact tokens from the provider's usage data -> llm_usage row (app/llm/usage.py)
  6. output check     an empty answer counts as a failure, try the next model (as before)

Steps 1-2 only touch the text the caller marks as user_input, never system prompts or document sources.
The pipeline already guards and masks that text, so today they change nothing; they are the one place
future agents (P2P) get the same protection.
"""
import asyncio
import json
import logging
import time
from dataclasses import dataclass

import httpx
from groq import AsyncGroq

from app.llm import usage
from app.llm.usage import Usage
from app.pipeline.guards import InputGuard
from app.settings import get_settings

log = logging.getLogger("chat.llm")


class AllModelsFailed(Exception):
    """Every model in the chain failed."""


class InputBlocked(AllModelsFailed):
    """The input guard middleware stopped the call (callers already handle AllModelsFailed)."""


class ContextTooLarge(InputBlocked):
    """C4: the facts block is over LLM_CONTEXT_MAX_CHARS (no model was called)."""


@dataclass(frozen=True)
class LLMResult:
    text: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int
    total_tokens: int | None = None
    cost_inr: float | None = None


def _field(obj, name: str):
    """Read a field from an SDK object or a plain dict."""
    if obj is None:
        return None
    return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)


def groq_usage(raw) -> Usage:
    """Groq (OpenAI-compatible): usage.prompt_tokens / completion_tokens / total_tokens and,
    when present, usage.prompt_tokens_details.cached_tokens (missing -> 0). No usage at all -> NULLs."""
    if raw is None:
        return Usage()
    cached = _field(_field(raw, "prompt_tokens_details"), "cached_tokens")
    return Usage(_field(raw, "prompt_tokens"), _field(raw, "completion_tokens"), _field(raw, "total_tokens"),
                 cached if cached is not None else 0)


def ollama_chat_usage(data: dict) -> Usage:
    """Ollama /api/chat: prompt_eval_count / eval_count. Total only when both were returned."""
    prompt, completion = data.get("prompt_eval_count"), data.get("eval_count")
    total = prompt + completion if prompt is not None and completion is not None else None
    return Usage(prompt, completion, total, None)


class LLMClient:
    def __init__(self, guard: InputGuard | None = None) -> None:
        s = get_settings()
        self._settings = s
        self._guard = guard or InputGuard(s.guard_rules_path)
        self._groq = AsyncGroq(
            api_key=s.groq_api_key.get_secret_value(), timeout=s.groq_timeout_s, max_retries=0
        )

    def _chain(self, tier: str) -> list[tuple[str, str]]:
        s = self._settings
        groq = (
            [s.groq_light_model, s.groq_heavy_model]
            if tier == "light"
            else [s.groq_heavy_model, s.groq_light_model]
        )
        chain = [("groq", m) for m in groq]
        if s.ollama_chat_model:
            chain.append(("ollama", s.ollama_chat_model))
        return chain

    # ---------- 1. input guard ----------
    def _input_guard(self, user_input: str | None, max_chars: int | None = None) -> None:
        if user_input is None:
            return
        result = self._guard.check(user_input, max_chars)
        if not result.passed:
            log.warning("llm_input_blocked", extra={"reason": result.reason_code, "step": usage.current_step()})
            raise InputBlocked(result.reason_code)

    # ---------- 2. PII masking ----------
    def _mask_pii(self, messages: list[dict], user_input: str | None) -> list[dict]:
        if not user_input:
            return messages
        masked = self._guard.mask_pii(user_input)
        if masked == user_input:
            return messages  # nothing to mask: the exact same messages go to the model
        return [dict(m, content=m["content"].replace(user_input, masked)) for m in messages]

    # ---------- 2b. context builder (C4) ----------
    def _masked(self, value):
        if isinstance(value, dict):
            return {str(k): self._masked(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._masked(v) for v in value]
        return self._guard.mask_pii(value) if isinstance(value, str) else value

    def _add_context(self, messages: list[dict], context: dict | None) -> list[dict]:
        """Facts as data: guarded (injection, secrets), PII-masked, size-capped, one extra user message."""
        if context is None:
            return messages
        text = json.dumps(self._masked(context), ensure_ascii=False, sort_keys=True)
        limit = self._settings.llm_context_max_chars
        if len(text) > limit:
            log.warning("llm_context_too_large", extra={"step": usage.current_step(), "chars": len(text)})
            raise ContextTooLarge(f"context over {limit} characters")
        result = self._guard.check(text, limit)
        if not result.passed:
            log.warning("llm_input_blocked", extra={"reason": result.reason_code, "step": usage.current_step(),
                                                    "part": "context"})
            raise InputBlocked(result.reason_code)
        return [*messages, {"role": "user", "content": f"<facts>\n{text}\n</facts>"}]

    # ---------- 4. model calls ----------
    async def _call_groq(self, model: str, messages: list[dict], json_mode: bool, max_tokens: int):
        kwargs: dict = {
            "model": model,
            "messages": messages,
            "temperature": 0.1,
            "max_completion_tokens": max_tokens,
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if model.startswith("openai/gpt-oss"):
            kwargs["extra_body"] = {"reasoning_effort": "low"}  # quick thinking, more room for the answer
        response = await self._groq.chat.completions.create(**kwargs)
        return response.choices[0].message.content or "", groq_usage(response.usage)

    async def _call_ollama(self, model: str, messages: list[dict], json_mode: bool, max_tokens: int):
        body = {"model": model, "messages": messages, "stream": False,
                "options": {"temperature": 0.1, "num_predict": max_tokens}}
        if json_mode:
            body["format"] = "json"
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(f"{self._settings.ollama_url}/api/chat", json=body)
            response.raise_for_status()
            data = response.json()
        return data["message"]["content"], ollama_chat_usage(data)

    # ---------- the chain ----------
    async def complete(
        self, messages: list[dict], *, tier: str = "heavy", json_mode: bool = False,
        max_tokens: int = 1500, user_input: str | None = None, guard_max_chars: int | None = None,
        context: dict | None = None,
    ) -> LLMResult:
        self._input_guard(user_input, guard_max_chars)      # 1 (guard_max_chars: P2.2 vendor quotes only)
        messages = self._mask_pii(messages, user_input)     # 2
        messages = self._add_context(messages, context)     # 2b (C4: facts as data, allow-listed steps only)
        # Light-tier requests (contextualize, classify, purchase extraction) give each Groq attempt at most
        # GROQ_LIGHT_TIMEOUT_S, then the fallback runs; heavy-tier requests keep the client's GROQ_TIMEOUT_S.
        limit = self._settings.groq_light_timeout_s if tier == "light" else None
        for attempt, (provider, model) in enumerate(self._chain(tier), start=1):   # 3 fallback
            start = time.perf_counter()
            try:                                            # 4 model call
                if provider == "groq":
                    text, used = await asyncio.wait_for(self._call_groq(model, messages, json_mode, max_tokens),
                                                        timeout=limit)
                else:
                    text, used = await self._call_ollama(model, messages, json_mode, max_tokens)
            except Exception as error:  # timeouts, rate limits, 5xx, bad key: try the next one
                usage.record(provider, model, Usage(), success=False,
                             latency_ms=round((time.perf_counter() - start) * 1000))
                log.warning("llm_call_failed",
                            extra={"provider": provider, "model": model, "error_type": type(error).__name__})
                continue
            latency = round((time.perf_counter() - start) * 1000)
            row = usage.record(provider, model, used, success=True, latency_ms=latency)  # 5
            if not text.strip():                            # 6 output check
                usage.mark_failed(row)
                log.warning("llm_empty_answer", extra={"provider": provider, "model": model})
                continue
            log.info("llm_call", extra={"provider": provider, "model": model, "latency_ms": latency,
                                        "input_tokens": used.prompt_tokens,
                                        "output_tokens": used.completion_tokens})
            if attempt > 1:     # P4.2: a model later in the chain answered (ff_llm_fallbacks_total)
                log.info("llm_fallback_used", extra={"tier": tier, "model": model, "attempt": attempt})
            return LLMResult(text.strip(), f"{provider}:{model}", used.prompt_tokens, used.completion_tokens,
                             latency, used.total_tokens, usage.cost_inr(provider, model, used))
        log.warning("llm_all_failed", extra={"tier": tier})   # P4.2: ff_llm_all_failed_total
        raise AllModelsFailed()
