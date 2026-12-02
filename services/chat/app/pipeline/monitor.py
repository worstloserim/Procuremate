"""P5 pipeline monitor (demo only; DESIGN.md section 11 "Pipeline monitor").

What Chat adds to the shared publisher (ff_observability.pipeline_events):
  step_detail()   the small, safe detail of each chat-graph node, made from the node's update (codes, counts,
                  scores, model names, token numbers; never the question, the answer or a chunk's text)
  note()          a node may add detail that only it knows (the output checks, the answer prompt size)
  tokens_*()      exact model tokens spent inside one node, from the llm_usage rows (never estimated)
  graph_shape()   nodes and edges of the compiled LangGraph (get_graph()) for the page
  for_viewer()    what one viewer may see of an event: document titles only when the viewer's roles may read that
                  document ("Document (no access)" otherwise), facts values only for finance admins and agents
"""
import copy
from contextvars import ContextVar

from ff_observability import pipeline_events as events

from app.llm import usage

STREAM_ROLES = ("finance_admin", "data_admin", "finance_support_agent")   # owner decision 3 (2 Dec)
FACTS_ROLES = frozenset({"finance_admin", "finance_support_agent"})
HIDDEN = "•••"
NO_ACCESS_TITLE = "Document (no access)"

# The type strip on each node: ai = a model is called, lc = a model with LangChain prompt/parser, code = plain code
# or data. Taken from the code, not from the mock: classify, contextualize and generate call the provider with plain
# message lists; only purchase (p2p_extract) uses ChatPromptTemplate + PydanticOutputParser. retrieve embeds the
# question with Ollama inside Knowledge.
NODE_TYPES = {
    "input_guard": "code", "classify": "ai", "contextualize": "ai", "about_me": "code", "purchase": "lc",
    "p2p_status": "code", "p2p_projects": "code", "cache_lookup": "code", "cache_validate": "code",
    "retrieve": "ai", "evidence_check": "code", "generate": "ai", "output_validate": "code",
    "cache_store": "code", "respond": "code",
}
RAG_MIRROR = {"evidence_check", "output_validate"}     # chat nodes that are also steps of the RAG zoom view

_note: ContextVar[dict | None] = ContextVar("pipeline_monitor_note", default=None)


def enabled() -> bool:
    return events.is_enabled()


def emit(graph: str, step: str, state: str, **kwargs) -> None:
    events.emit(graph, step, state, **kwargs)


# ---------------------------------------------------------------- per-node detail
def start_note():
    return _note.set({})


def end_note(token) -> dict:
    note = _note.get() or {}
    _note.reset(token)
    return note


def note(**detail) -> None:
    """Extra detail for the running node (only kept while the monitor is on)."""
    current = _note.get()
    if current is not None:
        current.update(detail)


def tokens_mark() -> int:
    ctx = usage._context.get()       # the request's usage context (app/llm/usage.py); None outside a request
    return len(ctx.rows) if ctx else 0


def tokens_since(mark: int) -> int | None:
    ctx = usage._context.get()
    if not ctx:
        return None
    numbers = [r.total_tokens for r in ctx.rows[mark:] if r.total_tokens is not None]
    return sum(numbers) if numbers else None


def step_detail(step: str, state: dict, update: dict, settings) -> dict:
    u = update or {}
    reason = u.get("reason")
    if step == "input_guard":
        return {"passed": not u.get("status"), "reason": reason}
    if step == "classify":
        return {"intent": u.get("intent_label"), "cacheable": u.get("cacheable"), "language": u.get("language"),
                "reason": reason}
    if step == "contextualize":
        return {"rewritten": u.get("standalone_question") != state.get("clean_question")}
    if step == "cache_lookup":
        return {"cache": "off" if not u.get("cache_key") else ("hit" if u.get("cached") else "miss")}
    if step == "cache_validate":
        return {"valid": u.get("status") == "ANSWERED"}
    if step == "retrieve":
        return {"chunks": len(u.get("chunks") or []), "reason": reason}
    if step == "evidence_check":
        best = max((c.get("similarity", 0.0) for c in state.get("chunks") or []), default=0.0)
        return {"best": round(float(best), 4), "min": settings.min_score, "pass": not u.get("status")}
    if step == "generate":
        return {"model": u.get("model"), "input_tokens": u.get("input_tokens"),
                "output_tokens": u.get("output_tokens"), "reason": reason}
    if step == "output_validate":
        return {"passed": u.get("status") == "ANSWERED", "reason": reason}
    if step == "cache_store":
        return {"stored": bool(state.get("cache_key")) and state.get("status") == "ANSWERED"
                and not state.get("from_cache")}
    if step == "respond":
        return {"status": u.get("status")}
    return {"reason": reason}


CHECK_NAMES = ("citation", "known_source", "numbers_grounded", "numbers_in_digits")   # validate_answer() order
CHECK_FAILS = {"NO_CITATION": 0, "UNKNOWN_SOURCE": 1, "UNGROUNDED_NUMBER": 2, "NUMBER_IN_WORDS": 3}


def output_checks(reason: str | None) -> list[dict]:
    """Which output checks ran and how each ended; the first failed check stops the rest (validate.py).
    A check that did not run is not listed."""
    failed = CHECK_FAILS.get(reason) if reason else None
    if failed is None:
        return [{"name": n, "ok": True} for n in CHECK_NAMES]
    return [{"name": n, "ok": True} for n in CHECK_NAMES[:failed]] + [{"name": CHECK_NAMES[failed], "ok": False}]


# ---------------------------------------------------------------- graph for the page
def graph_shape(compiled) -> dict:
    g = compiled.get_graph()
    hidden = {"__start__", "__end__"}
    nodes = [{"id": n, "type": NODE_TYPES.get(n, "code")} for n in g.nodes if n not in hidden]
    edges = [{"source": e.source, "target": e.target, "conditional": bool(e.conditional)}
             for e in g.edges if e.source not in hidden and e.target not in hidden]
    return {"nodes": nodes, "edges": edges}


# ---------------------------------------------------------------- what one viewer sees
def _hide(value):
    if isinstance(value, dict):
        return {k: _hide(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_hide(v) for v in value]
    return HIDDEN


def for_viewer(event: dict, roles) -> dict:
    """Deny by default: a row without access_roles shows no title. access_roles never leaves Chat."""
    roles = frozenset(roles)
    out = copy.deepcopy(event)
    detail = out.get("detail")
    if not isinstance(detail, dict):
        return out
    rows = detail.get("rows")
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict):
                allowed = set(row.pop("access_roles", None) or [])
                if not allowed & roles:
                    row["title"], row["section"] = NO_ACCESS_TITLE, None
    if "facts" in detail and not roles & FACTS_ROLES:
        detail["facts"] = _hide(detail["facts"])
    return out
