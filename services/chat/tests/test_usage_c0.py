"""C0: Usage & cost page support - fallbacks in the exact totals, models without a price (never a silent 0),
"all time", and a guard test: no code calls a model client outside the provider."""
import ast
import pathlib
import re
import uuid
from datetime import date, datetime, timezone

import pytest

from app.llm import usage
from app.models import LlmUsage
from app.settings import get_settings

DAY = date(2001, 2, 3)


def _row(**values) -> LlmUsage:
    base = dict(service="chat", step="classify", provider="groq", model="openai/gpt-oss-20b", success=True,
                created_at=datetime(2001, 2, 3, 10, tzinfo=timezone.utc))
    return LlmUsage(**{**base, **values})


@pytest.mark.asyncio
async def test_a_fallback_is_a_success_after_a_failed_attempt_in_the_same_request_and_step(session):
    t0 = datetime(2001, 2, 3, 10, tzinfo=timezone.utc)
    t1 = datetime(2001, 2, 3, 10, 0, 5, tzinfo=timezone.utc)
    session.add_all([
        _row(request_id="r-fb", success=False, created_at=t0),                                # light failed
        _row(request_id="r-fb", model="openai/gpt-oss-120b", prompt_tokens=10, completion_tokens=2,
             total_tokens=12, created_at=t1),                                                 # heavy answered
        _row(request_id="r-ok", prompt_tokens=5, completion_tokens=1, total_tokens=6),        # first try ok
        _row(request_id="r-ok", step="generate", success=False, created_at=t1),               # other step
        _row(request_id=None, prompt_tokens=5, completion_tokens=1, total_tokens=6),          # no request id
    ])
    await session.flush()
    report = await usage.report(session, DAY, DAY)
    assert report["totals"]["fallbacks"] == 1
    assert report["totals"]["failed_calls"] == 2
    models = {m["model"]: m for m in report["by_model"]}
    assert models["openai/gpt-oss-120b"]["fallbacks"] == 1 and models["openai/gpt-oss-20b"]["fallbacks"] == 0


@pytest.mark.asyncio
async def test_all_time_starts_on_the_first_stored_day(session):
    session.add(_row(request_id=f"r-{uuid.uuid4()}", created_at=datetime(2000, 1, 1, 5, tzinfo=timezone.utc)))
    await session.flush()
    assert await usage.earliest_day(session) <= date(2000, 1, 1)


def test_models_without_a_price_are_named(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_prices_inr", {"openai/gpt-oss-20b": {"input": 8, "output": 25},
                                                     "openai/gpt-oss-120b": {"input": 13}})
    chain = [("groq", "openai/gpt-oss-20b"), ("groq", "openai/gpt-oss-120b"), ("ollama", "llama3.2")]
    assert usage.missing_prices(chain) == ["openai/gpt-oss-120b"]      # Ollama is free; no output price -> missing


def test_the_startup_warning_names_the_model(monkeypatch):
    from app import main
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_prices_inr", {})
    warned = []
    monkeypatch.setattr(main.log, "warning", lambda msg, extra=None: warned.append((msg, extra)))
    missing = main.warn_missing_prices()
    assert settings.groq_light_model in missing and settings.groq_heavy_model in missing
    assert warned == [("llm_price_missing", {"models": missing})]


# ---------------------------------------------------------------- guard: one provider for every model call
ROOT = pathlib.Path(__file__).resolve().parents[3]
CLIENT_NAMES = {"AsyncGroq", "Groq", "ChatGroq", "ChatOllama", "ChatOpenAI", "AsyncOpenAI", "OpenAI"}
CHAT_URLS = re.compile(r"/api/chat|/api/generate")
ALLOWED = {pathlib.Path("services/chat/app/llm/provider.py")}


def _uses(tree: ast.AST) -> list[int]:
    """Lines that name a model client (imports, names, attributes) or put Ollama's chat URL in a string.
    Docstrings are text, not calls, and are skipped."""
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.body
            and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
    lines = []
    for n in ast.walk(tree):
        names = []
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            names = [a.name.split(".")[-1] for a in n.names]
        elif isinstance(n, ast.Name):
            names = [n.id]
        elif isinstance(n, ast.Attribute):
            names = [n.attr]
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
            if CHAT_URLS.search(n.value):
                lines.append(n.lineno)
        if CLIENT_NAMES & set(names):
            lines.append(n.lineno)
    return lines


def test_no_code_calls_a_model_client_outside_the_provider():
    """P2P_DESIGN section 10: ChatGroq / ChatOllama (and the Groq SDK, Ollama /api/chat) only in Chat's provider,
    so there is one fallback chain and one token log. Embeddings (/api/embed) are not chat models."""
    found = []
    for path in (ROOT / "services").rglob("*.py"):
        rel = path.relative_to(ROOT)
        if "tests" in rel.parts or ".venv" in rel.parts or rel in ALLOWED or "alembic" in rel.parts:
            continue
        found += [f"{rel}:{no}" for no in _uses(ast.parse(path.read_text(encoding="utf-8-sig")))]
    assert found == [], f"model client used outside app/llm/provider.py: {found}"


def test_the_guard_finds_a_direct_call():
    code = "from langchain_groq import ChatGroq\nllm = ChatGroq(model='x')\nurl = 'http://o/api/chat'\n"
    assert sorted(set(_uses(ast.parse(code)))) == [1, 2, 3]
