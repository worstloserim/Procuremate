"""The question pipeline as one LangGraph run per question (design: Chat > Pipeline).

input_guard -> contextualize -> classify -> cache_lookup
   -> (hit)  cache_validate -> respond
   -> (miss) retrieve -> evidence_check -> generate -> output_validate -> cache_store -> respond
Any step can end early with a status; the respond node turns a status into a message.
"""
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, TypedDict

from ff_auth import UserPrincipal, scope_hash
from langgraph.graph import END, START, StateGraph

from app.cache.answer_cache import AnswerCache, cache_key
from app.clients.identity import IdentityClient
from app.clients.knowledge import KnowledgeClient, KnowledgeUnavailable
from app.llm import usage
from app.llm.provider import AllModelsFailed, LLMClient
from app.pipeline.guards import InputGuard
from app.pipeline import steps
from app.pipeline.prompts import ANSWER_SYSTEM, INTENT_SYSTEM, REWRITE_SYSTEM, build_context
from app.pipeline.validate import validate_answer
from app.settings import Settings

log = logging.getLogger("chat.pipeline")

MESSAGES = {
    "BLOCKED_INPUT": "I can't help with that request. Please ask a question about company finance policies.",
    "GREETING": "Hello! Ask me about company finance policies, for example travel limits or expense claims.",
    "OUT_OF_SCOPE": "I can only answer questions about company finance policies and documents.",
    "NO_EVIDENCE": "I couldn't find a reliable answer in the finance documents you can access. "
                   "Finance support can help with this.",
    "NEEDS_HUMAN": "This needs a finance support person. Human support is not connected in this "
                   "version yet, so please contact the finance team directly.",
    "SERVICE_ERROR": "The assistant is temporarily unavailable. Please try again in a minute.",
}
INTENTS = {"finance_question", "greeting", "about_me", "out_of_scope", "unsafe", "needs_human"}
ROLE_NAMES = {
    "employee": "Finance Employee", "finance_support_agent": "Finance Support Agent",
    "finance_admin": "Finance Administrator", "knowledge_admin": "Knowledge Administrator",
    "auditor": "Auditor",
}


class ChatState(TypedDict, total=False):
    question: str
    principal: UserPrincipal
    history: list[dict]
    memory: str
    clean_question: str
    standalone_question: str
    intent_label: str
    cacheable: bool
    scope: str
    cache_key: str | None
    cached: dict | None
    chunks: list[dict]
    sources: list[dict]
    draft: str
    answer: str
    citations: list[dict]
    status: str | None
    reason: str | None
    model: str | None
    input_tokens: int | None
    output_tokens: int | None
    latency_ms: int | None
    generate_tokens: int | None   # exact total tokens of the generate call (saved by a later cache hit)
    generate_cost: float | None
    from_cache: bool


def _citation(n: int, source: dict) -> dict:
    return {
        "marker": f"S{n}",
        "document_id": source["document_id"],
        "version_id": source["version_id"],
        "title": source["title"],
        "version": source["version"],
        "section_title": source.get("section_title"),
        "page_number": source.get("page_number"),
    }


class ChatPipeline:
    def __init__(
        self, *, settings: Settings, llm: LLMClient, knowledge: KnowledgeClient,
        cache: AnswerCache, guard: InputGuard, identity: IdentityClient | None = None,
    ) -> None:
        self.s, self.llm, self.knowledge, self.cache, self.guard = settings, llm, knowledge, cache, guard
        self.identity = identity
        self.graph = self._build()

    # ---------- nodes ----------
    async def input_guard(self, state: ChatState) -> dict:
        result = self.guard.check(state["question"])
        if not result.passed:
            return {"status": "BLOCKED_INPUT", "reason": result.reason_code}
        return {"clean_question": result.sanitized_text, "scope": scope_hash(state["principal"])}

    async def contextualize(self, state: ChatState) -> dict:
        """Follow-ups ('and in Delhi?') become one standalone question, using recent turns and memory."""
        question = state["clean_question"]
        history = state.get("history") or []
        if not history and not state.get("memory"):
            return {"standalone_question": question}
        recent = "\n".join(f"{m['role']}: {m['content'][:500]}" for m in history[-self.s.recent_turns:])
        prompt = (f"Memory:\n{state.get('memory') or 'none'}\n\n"
                  f"Recent conversation:\n{recent or 'none'}\n\nLatest message: {question}")
        try:
            result = await self.llm.complete(
                [{"role": "system", "content": REWRITE_SYSTEM}, {"role": "user", "content": prompt}],
                tier="light", max_tokens=300, user_input=question,
            )
            rewritten = result.text.strip().strip('"').strip()
        except AllModelsFailed:
            rewritten = question
        check = self.guard.check(rewritten) if rewritten else None
        if not check or not check.passed:
            rewritten = question  # never let a rewrite smuggle something past the guard
        else:
            rewritten = check.sanitized_text
        return {"standalone_question": rewritten}

    async def classify(self, state: ChatState) -> dict:
        try:
            result = await self.llm.complete(
                [{"role": "system", "content": INTENT_SYSTEM},
                 {"role": "user", "content": state["standalone_question"]}],
                tier="light", json_mode=True, max_tokens=400, user_input=state["standalone_question"],
            )
        except AllModelsFailed:
            return {"status": "SERVICE_ERROR", "reason": "LLM_UNAVAILABLE"}
        try:
            data = json.loads(result.text)
            label = data.get("intent") if data.get("intent") in INTENTS else "finance_question"
            cacheable = bool(data.get("cacheable", False))
        except (json.JSONDecodeError, AttributeError):
            label, cacheable = "finance_question", False
        update: dict[str, Any] = {"intent_label": label, "cacheable": cacheable}
        if label == "unsafe":
            update.update(status="BLOCKED_INPUT", reason="UNSAFE_INTENT")
        elif label == "greeting":
            update["status"] = "GREETING"
        elif label == "out_of_scope":
            update["status"] = "OUT_OF_SCOPE"
        elif label == "needs_human":
            update["status"] = "NEEDS_HUMAN"
        return update

    async def about_me(self, state: ChatState) -> dict:
        """The employee's own profile: from Identity with their own token, else from the token itself."""
        p = state["principal"]
        profile = await self.identity.me(p.token) if self.identity else None
        name = (profile or {}).get("full_name")
        department = (profile or {}).get("department") or p.department
        roles = [r["role"] for r in (profile or {}).get("roles", [])] or sorted(p.role_keys)
        role_text = ", ".join(ROLE_NAMES.get(r, r) for r in roles) or "no roles"
        who = f"You are {name} ({p.email})." if name else f"You are signed in as {p.email}."
        dept = f" Department: {department}." if department else ""
        answer = (f"{who}{dept} Your roles: {role_text}. "
                  "You can see answers only from finance documents shared with these roles.")
        return {"status": "ANSWERED", "answer": answer, "citations": [], "from_cache": False,
                "model": "profile"}

    async def cache_lookup(self, state: ChatState) -> dict:
        if not (self.s.cache_enabled and state.get("cacheable")):
            log.info("cache_result", extra={"result": "off"})
            return {"cache_key": None, "cached": None}
        key = cache_key(state["scope"], self.s.prompt_version, state["standalone_question"])
        cached = await self.cache.get(state["scope"], key)
        log.info("cache_result", extra={"result": "hit" if cached else "miss"})  # -> ff_cache_lookups_total
        return {"cache_key": key, "cached": cached}

    async def cache_validate(self, state: ChatState) -> dict:
        cached = state["cached"]
        try:
            ok = await self.knowledge.citations_valid(state["principal"].token, cached["citations"])
        except Exception as error:  # Knowledge down, 404, 5xx...: never crash, just skip the cache
            log.warning("cache_validate_failed", extra={"error_type": type(error).__name__})
            ok = False
        if not ok:
            log.info("cache_result", extra={"result": "invalidated"})  # cited document changed or retired
            await self.cache.delete(state["scope"], state["cache_key"])
            return {"cached": None}
        usage.saved(cached.get("model"), cached.get("tokens"), cached.get("cost_inr"))  # tokens_saved row
        return {"status": "ANSWERED", "answer": cached["answer"], "citations": cached["citations"],
                "model": cached.get("model"), "from_cache": True}

    async def retrieve(self, state: ChatState) -> dict:
        try:
            chunks = await self.knowledge.search(
                state["principal"].token, state["standalone_question"], self.s.retrieval_k
            )
        except KnowledgeUnavailable:
            return {"status": "SERVICE_ERROR", "reason": "KNOWLEDGE_UNAVAILABLE"}
        return {"chunks": chunks}

    async def evidence_check(self, state: ChatState) -> dict:
        chunks = state.get("chunks") or []
        best = max((c["similarity"] for c in chunks), default=0.0)
        if best < self.s.min_score:
            return {"status": "NO_EVIDENCE", "reason": f"BEST_SCORE_{best:.2f}"}
        return {"sources": chunks[:5]}

    async def generate(self, state: ChatState) -> dict:
        prompt = f"Sources:\n{build_context(state['sources'])}\n\nQuestion: {state['standalone_question']}"
        try:
            result = await self.llm.complete(
                [{"role": "system", "content": ANSWER_SYSTEM}, {"role": "user", "content": prompt}],
                tier="heavy", max_tokens=1500, user_input=state["standalone_question"],
            )
        except AllModelsFailed:
            return {"status": "SERVICE_ERROR", "reason": "LLM_UNAVAILABLE"}
        update = {"model": result.model, "input_tokens": result.input_tokens,
                  "output_tokens": result.output_tokens, "latency_ms": result.latency_ms,
                  "generate_tokens": result.total_tokens, "generate_cost": result.cost_inr}
        if result.text.strip().upper().startswith("NOT_FOUND"):
            update.update(status="NO_EVIDENCE", reason="MODEL_NOT_FOUND")
        else:
            update["draft"] = result.text
        return update

    async def output_validate(self, state: ChatState) -> dict:
        check = validate_answer(state["draft"], state["sources"])
        if not check.ok:
            log.warning("answer_rejected", extra={"reason": check.reason})
            return {"status": "NO_EVIDENCE", "reason": check.reason}
        return {
            "status": "ANSWERED",
            "answer": self.guard.mask_pii(check.text),
            "citations": [_citation(n, state["sources"][n - 1]) for n in check.used_markers],
            "from_cache": False,
        }

    async def cache_store(self, state: ChatState) -> dict:
        if (state.get("status") == "ANSWERED" and state.get("cache_key")
                and not state.get("from_cache")
                and not (state.get("model") or "").startswith("ollama:")):
            await self.cache.store(state["scope"], state["cache_key"], {
                "answer": state["answer"], "citations": state["citations"], "model": state.get("model"),
                "prompt_version": self.s.prompt_version,
                # exact usage of the generate call: what a cache hit saves (design: saved = generate only)
                "tokens": state.get("generate_tokens"), "cost_inr": state.get("generate_cost"),
                "created_at": datetime.now(timezone.utc).isoformat(),
            })
        return {}

    async def respond(self, state: ChatState) -> dict:
        status = state.get("status") or "SERVICE_ERROR"
        if status != "ANSWERED":
            return {"status": status, "answer": MESSAGES[status], "citations": []}
        return {"status": status}

    # ---------- wiring ----------
    @staticmethod
    def _timed(step: str, node):
        """Log every step with its time and result, so the flow is visible (scripts/trace.ps1)."""
        async def run(state: ChatState) -> dict:
            start = time.perf_counter()
            steps.step_started(step)                     # live progress, only for /v1/chat/stream
            with usage.step(step):                       # llm_usage.step for model calls in this node
                update = await node(state)
            ms = round((time.perf_counter() - start) * 1000)
            result = (update or {}).get("status") or "continue"
            log.info("pipeline_step", extra={
                "step": step, "ms": ms, "result": result, "detail": (update or {}).get("reason"),
            })
            steps.step_finished(step, ms, result)
            return update
        return run

    @staticmethod
    def _stop_or(next_node: str):
        return lambda state: "respond" if state.get("status") else next_node

    def _build(self):
        g = StateGraph(ChatState)
        for name in ["input_guard", "contextualize", "classify", "about_me", "cache_lookup", "cache_validate",
                     "retrieve", "evidence_check", "generate", "output_validate", "cache_store", "respond"]:
            g.add_node(name, self._timed(name, getattr(self, name)))
        g.add_edge(START, "input_guard")
        g.add_conditional_edges("input_guard", self._stop_or("contextualize"), ["contextualize", "respond"])
        g.add_edge("contextualize", "classify")
        g.add_conditional_edges(
            "classify",
            lambda s: "respond" if s.get("status") else ("about_me" if s.get("intent_label") == "about_me" else "cache_lookup"),
            ["about_me", "cache_lookup", "respond"],
        )
        g.add_edge("about_me", "respond")
        g.add_conditional_edges(
            "cache_lookup", lambda s: "cache_validate" if s.get("cached") else "retrieve",
            ["cache_validate", "retrieve"],
        )
        g.add_conditional_edges("cache_validate", self._stop_or("retrieve"), ["retrieve", "respond"])
        g.add_conditional_edges("retrieve", self._stop_or("evidence_check"), ["evidence_check", "respond"])
        g.add_conditional_edges("evidence_check", self._stop_or("generate"), ["generate", "respond"])
        g.add_conditional_edges("generate", self._stop_or("output_validate"), ["output_validate", "respond"])
        g.add_edge("output_validate", "cache_store")
        g.add_edge("cache_store", "respond")
        g.add_edge("respond", END)
        return g.compile()

    async def run(
        self, principal: UserPrincipal, question: str, *, history: list[dict] | None = None,
        memory: str = "",
    ) -> ChatState:
        return await self.graph.ainvoke({
            "question": question, "principal": principal, "history": history or [],
            "memory": memory, "from_cache": False,
        })
