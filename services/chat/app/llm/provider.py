"""Provider-agnostic model calls with the design's fallback chain:
light Groq model -> heavy Groq model -> local Ollama (if configured)."""
import logging
import time
from dataclasses import dataclass

import httpx
from groq import AsyncGroq

from app.settings import get_settings

log = logging.getLogger("chat.llm")


class AllModelsFailed(Exception):
    """Every model in the chain failed."""


@dataclass(frozen=True)
class LLMResult:
    text: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int


class LLMClient:
    def __init__(self) -> None:
        s = get_settings()
        self._settings = s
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
        usage = response.usage
        return (
            response.choices[0].message.content or "",
            getattr(usage, "prompt_tokens", None),
            getattr(usage, "completion_tokens", None),
        )

    async def _call_ollama(self, model: str, messages: list[dict], json_mode: bool, max_tokens: int):
        body = {"model": model, "messages": messages, "stream": False,
                "options": {"temperature": 0.1, "num_predict": max_tokens}}
        if json_mode:
            body["format"] = "json"
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(f"{self._settings.ollama_url}/api/chat", json=body)
            response.raise_for_status()
            data = response.json()
        return data["message"]["content"], data.get("prompt_eval_count"), data.get("eval_count")

    async def complete(
        self, messages: list[dict], *, tier: str = "heavy", json_mode: bool = False,
        max_tokens: int = 1500,
    ) -> LLMResult:
        for provider, model in self._chain(tier):
            start = time.perf_counter()
            try:
                if provider == "groq":
                    text, tin, tout = await self._call_groq(model, messages, json_mode, max_tokens)
                else:
                    text, tin, tout = await self._call_ollama(model, messages, json_mode, max_tokens)
            except Exception as error:  # timeouts, rate limits, 5xx, bad key: try the next one
                log.warning("llm_call_failed",
                            extra={"provider": provider, "model": model, "error_type": type(error).__name__})
                continue
            if not text.strip():
                log.warning("llm_empty_answer", extra={"provider": provider, "model": model})
                continue
            latency = round((time.perf_counter() - start) * 1000)
            log.info("llm_call", extra={"provider": provider, "model": model, "latency_ms": latency,
                                        "input_tokens": tin, "output_tokens": tout})
            return LLMResult(text.strip(), f"{provider}:{model}", tin, tout, latency)
        raise AllModelsFailed()
