"""The question pipeline as one LangGraph run per question (design: Chat > Pipeline).

input_guard -> classify -> contextualize -> cache_lookup
   -> (hit)  cache_validate -> respond
   -> (miss) retrieve -> evidence_check -> generate -> output_validate -> cache_store -> respond
Any step can end early with a status; the respond node turns a status into a message.
classify reads the ORIGINAL message (last 2 turns as context); contextualize (the rewrite for search and the cache
key) runs only for finance questions (P1.5 fixes D1 and D5: right intent, one model call less elsewhere).

P2P Request agent (Batch P1.5, docs/P2P_DESIGN.md section 10), never cached:
   input_guard -(open purchase step)-> purchase -> respond   (or, when the employee changed the topic,
                                                              purchase -> classify -> ... as above)
   classify: purchase_request -> purchase | ticket_status -> p2p_status | my_projects -> p2p_projects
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
from app.clients.p2p import P2PClient
from app.llm import usage
from app.llm.provider import AllModelsFailed, LLMClient
from app.pipeline.guards import InputGuard
from app.pipeline import hinglish, monitor, steps
from app.pipeline.p2p_agent import RequestAgent
from app import texts
from app.pipeline.prompts import INTENT_SYSTEM, REWRITE_SYSTEM, answer_system, build_context
from app.pipeline.validate import validate_answer
from app.settings import Settings

log = logging.getLogger("chat.pipeline")

# Fixed answers per status, English (the texts in both languages are in app/texts.py, keys chat.<STATUS>)
MESSAGES = {status: texts.say(f"chat.{status}", lang="en") for status in (
    "BLOCKED_INPUT", "GREETING", "OUT_OF_SCOPE", "NO_EVIDENCE", "NEEDS_HUMAN", "SERVICE_ERROR")}
INTENTS = {"finance_question", "greeting", "about_me", "out_of_scope", "unsafe", "needs_human",
           "purchase_request", "ticket_status", "my_projects"}
P2P_NODES = {"purchase_request": "purchase", "ticket_status": "p2p_status", "my_projects": "p2p_projects"}
CLASSIFY_CONTEXT_TURNS = 2      # classify sees the last 2 messages as context (fix D1)
CLASSIFY_CONTEXT_CHARS = 200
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
    summary: str | None          # this chat's latest summary only (memory also holds other chats)
    clean_question: str
    standalone_question: str
    intent_label: str
    cacheable: bool
    language: str                # "en" | "hinglish": the reply language (classify, or the purchase extraction)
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
    # P2P Request agent (c0005 messages.p2p_step)
    p2p_step: dict | None        # in: the open purchase step from the chat's last answer
    p2p_next: dict | None        # out: the step to save on this answer (None = no open step)
    p2p_left: bool               # the employee changed the topic: continue the normal way
    actions: list[dict]          # reply buttons [{label, reply}]
    fixed_answer: bool           # respond keeps this answer (P2P text) even when the status is not ANSWERED
    p2p_drafts: Any              # memory.P2PDrafts: the user's own earlier purchase steps, read only on demand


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
        p2p: P2PClient | None = None,
    ) -> None:
        self.s, self.llm, self.knowledge, self.cache, self.guard = settings, llm, knowledge, cache, guard
        self.identity = identity
        self.agent = RequestAgent(llm, p2p)
        self.graph = self._build()

    # ---------- nodes ----------
    async def input_guard(self, state: ChatState) -> dict:
        result = self.guard.check(state["question"])
        if not result.passed:   # owner decision 2 Dec: the refusal follows the user's language (plain code, no model)
            return {"status": "BLOCKED_INPUT", "reason": result.reason_code,
                    "language": "hinglish" if hinglish.looks_hinglish(state["question"]) else "en"}
        return {"clean_question": result.sanitized_text, "scope": scope_hash(state["principal"])}

    async def contextualize(self, state: ChatState) -> dict:
        """Follow-ups ('and in Delhi?') become one standalone question, using recent turns and memory."""
        question = state["clean_question"]
        history = state.get("history") or []
        # owner decision 2 Dec: a Hinglish first message is rewritten too, so the search question is English
        if not history and not state.get("memory") and state.get("language") != "hinglish":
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
        """Intent of the employee's ORIGINAL message (fix D1): a rewrite may add context but must never turn
        "I need 2 laptops" into a policy question. The last turns are given as context only."""
        question = state["clean_question"]
        recent = "\n".join(f"{m['role']}: {' '.join(str(m['content']).split())[:CLASSIFY_CONTEXT_CHARS]}"
                           for m in (state.get("history") or [])[-CLASSIFY_CONTEXT_TURNS:])
        system = INTENT_SYSTEM + (f"\n\nEarlier in this chat (context only; classify the latest message):\n{recent}"
                                  if recent else "")
        try:
            result = await self.llm.complete(
                [{"role": "system", "content": system}, {"role": "user", "content": question}],
                tier="light", json_mode=True, max_tokens=400, user_input=question,
            )
        except AllModelsFailed:
            return {"status": "SERVICE_ERROR", "reason": "LLM_UNAVAILABLE",
                    "language": "hinglish" if hinglish.looks_hinglish(question) else "en"}
        fallback = "hinglish" if hinglish.looks_hinglish(question) else "en"
        try:
            data = json.loads(result.text)
            label = data.get("intent") if data.get("intent") in INTENTS else "finance_question"
            cacheable = bool(data.get("cacheable", False))
            language = texts.norm(data.get("language"))      # same call; missing or unknown -> "en"
        except (json.JSONDecodeError, AttributeError):
            label, cacheable, language = "finance_question", False, "en"
        if language == "en":            # owner decision 2 Dec: 2+ clear Hinglish words win over "en"
            language = fallback
        update: dict[str, Any] = {"intent_label": label, "cacheable": cacheable, "language": language}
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

    # ---------- P2P Request agent (app/pipeline/p2p_agent.py) ----------
    async def purchase(self, state: ChatState) -> dict:
        """New purchase request, or the employee's answer to the open purchase step. The AI step gets the same
        context as contextualize: recent turns of this chat and its summary (plus the current slots)."""
        result = await self.agent.purchase(state["principal"], state["clean_question"], state.get("p2p_step"),
                                           history=state.get("history"), summary=state.get("summary"),
                                           drafts=state.get("p2p_drafts"), language=state.get("language"))
        if result.get("p2p_left") and state.get("intent_label"):
            # classify already ran in this message and said purchase_request, but it is not a purchase (a ticket,
            # hotel, cab, food...): answer it as a finance question, without a second classify call (owner, 2 Dec)
            result["intent_label"] = "finance_question"
        return result

    async def p2p_status(self, state: ChatState) -> dict:
        return await self.agent.status(state["principal"], state["clean_question"],
                                       language=state.get("language") or "en")

    async def p2p_projects(self, state: ChatState) -> dict:
        return await self.agent.projects(state["principal"], language=state.get("language"))

    async def cache_lookup(self, state: ChatState) -> dict:
        if not (self.s.cache_enabled and state.get("cacheable")):
            log.info("cache_result", extra={"result": "off"})
            return {"cache_key": None, "cached": None}
        key = cache_key(state["scope"], self.s.prompt_version, state["standalone_question"],
                        language=state.get("language") or "en")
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
        # P5 monitor (RAG zoom): answer_prompt and groq_generate are the two halves of this node; no-op when off
        started = time.perf_counter()
        monitor.emit("rag", "answer_prompt", "running")
        prompt = f"Sources:\n{build_context(state['sources'])}\n\nQuestion: {state['standalone_question']}"
        monitor.emit("rag", "answer_prompt", "done", ms=round((time.perf_counter() - started) * 1000),
                     result="continue", detail={"sources": len(state["sources"]), "prompt_chars": len(prompt)})
        monitor.emit("rag", "groq_generate", "running")
        started = time.perf_counter()
        try:
            result = await self.llm.complete(
                [{"role": "system", "content": answer_system(state.get("language"))},
                 {"role": "user", "content": prompt}],
                tier="heavy", max_tokens=1500, user_input=state["standalone_question"],
            )
        except AllModelsFailed:
            monitor.emit("rag", "groq_generate", "done", ms=round((time.perf_counter() - started) * 1000),
                         result="SERVICE_ERROR", detail={"reason": "LLM_UNAVAILABLE"})
            return {"status": "SERVICE_ERROR", "reason": "LLM_UNAVAILABLE"}
        not_found = result.text.strip().upper().startswith("NOT_FOUND")
        monitor.emit("rag", "groq_generate", "done", ms=round((time.perf_counter() - started) * 1000),
                     result="NO_EVIDENCE" if not_found else "continue",
                     detail={"model": result.model, "input_tokens": result.input_tokens,
                             "output_tokens": result.output_tokens, "tokens": result.total_tokens})
        update = {"model": result.model, "input_tokens": result.input_tokens,
                  "output_tokens": result.output_tokens, "latency_ms": result.latency_ms,
                  "generate_tokens": result.total_tokens, "generate_cost": result.cost_inr}
        if not_found:
            update.update(status="NO_EVIDENCE", reason="MODEL_NOT_FOUND")
        else:
            update["draft"] = result.text
        return update

    async def output_validate(self, state: ChatState) -> dict:
        check = validate_answer(state["draft"], state["sources"])
        monitor.note(checks=monitor.output_checks(check.reason))    # P5 monitor: which checks ran (no text)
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
        if status != "ANSWERED" and not state.get("fixed_answer"):
            return {"status": status, "answer": texts.say(f"chat.{status}", lang=state.get("language") or "en"),
                    "citations": []}
        return {"status": status}

    # ---------- wiring ----------
    def _timed(self, step: str, node):
        """Log every step with its time and result, so the flow is visible (scripts/trace.ps1).
        P5: with PIPELINE_VIEW_ENABLED the same step also goes to the pipeline monitor (fire and forget)."""
        async def run(state: ChatState) -> dict:
            start = time.perf_counter()
            steps.step_started(step)                     # live progress, only for /v1/chat/stream
            watching = monitor.enabled()
            if watching:
                monitor.emit("chat", step, "running")
                if step in monitor.RAG_MIRROR:
                    monitor.emit("rag", step, "running")
                note, mark = monitor.start_note(), monitor.tokens_mark()
            try:
                with usage.step(step):                   # llm_usage.step for model calls in this node
                    update = await node(state)
            finally:
                extra = monitor.end_note(note) if watching else {}
            ms = round((time.perf_counter() - start) * 1000)
            result = (update or {}).get("status") or "continue"
            log.info("pipeline_step", extra={
                "step": step, "ms": ms, "result": result, "detail": (update or {}).get("reason"),
            })
            steps.step_finished(step, ms, result)
            if watching:
                self._monitor_done(step, state, update, ms, result, extra, mark)
            return update
        return run

    def _monitor_done(self, step, state, update, ms, result, extra, mark) -> None:
        """The monitor never breaks a request: any problem here is ignored."""
        try:
            detail = {**monitor.step_detail(step, state, update, self.s), **extra,
                      "tokens": monitor.tokens_since(mark)}
            monitor.emit("chat", step, "done", ms=ms, result=result, detail=detail)
            if step in monitor.RAG_MIRROR:
                monitor.emit("rag", step, "done", ms=ms, result=result, detail=detail)
            if step == "respond":
                monitor.emit("chat", "run_end", "done", result=(update or {}).get("status"))
        except Exception:
            log.debug("pipeline_monitor_skipped", extra={"step": step})

    @staticmethod
    def _after_classify(state: ChatState) -> str:
        if state.get("status"):
            return "respond"
        label = state.get("intent_label")
        if label == "about_me":
            return "about_me"
        return P2P_NODES.get(label, "contextualize")

    @staticmethod
    def _after_purchase(state: ChatState) -> str:
        """Left the purchase dialog: an open step had no classify yet -> classify; a new request was classified
        already (now finance_question) -> contextualize, so classify never runs twice in one message."""
        if state.get("status") or not state.get("p2p_left"):
            return "respond"
        return "contextualize" if state.get("intent_label") else "classify"

    @staticmethod
    def _stop_or(next_node: str):
        return lambda state: "respond" if state.get("status") else next_node

    def _build(self):
        g = StateGraph(ChatState)
        for name in ["input_guard", "contextualize", "classify", "about_me", "purchase", "p2p_status",
                     "p2p_projects", "cache_lookup", "cache_validate", "retrieve", "evidence_check", "generate",
                     "output_validate", "cache_store", "respond"]:
            g.add_node(name, self._timed(name, getattr(self, name)))
        g.add_edge(START, "input_guard")
        g.add_conditional_edges(
            "input_guard",
            lambda s: "respond" if s.get("status") else ("purchase" if s.get("p2p_step") else "classify"),
            ["purchase", "classify", "respond"],
        )
        g.add_conditional_edges("classify", self._after_classify,
                                ["about_me", "purchase", "p2p_status", "p2p_projects", "contextualize", "respond"])
        g.add_edge("contextualize", "cache_lookup")   # the rewrite is needed only for search and the cache key
        g.add_edge("about_me", "respond")
        g.add_conditional_edges(   # p2p_left: the employee asked something else, answer it the normal way
            "purchase", self._after_purchase, ["classify", "contextualize", "respond"],
        )
        g.add_edge("p2p_status", "respond")
        g.add_edge("p2p_projects", "respond")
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
        memory: str = "", p2p_step: dict | None = None, summary: str | None = None, p2p_drafts=None,
    ) -> ChatState:
        return await self.graph.ainvoke({
            "question": question, "principal": principal, "history": history or [],
            "memory": memory, "from_cache": False, "p2p_step": p2p_step, "summary": summary,
            "p2p_drafts": p2p_drafts,
        })
