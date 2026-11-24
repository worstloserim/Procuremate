"""D7: a slow light-tier Groq call is cut at GROQ_LIGHT_TIMEOUT_S and the existing fallback runs; the heavy tier
keeps GROQ_TIMEOUT_S. No real Groq: the model call is a fake that sleeps."""
import asyncio

import pytest

from app.llm import usage
from app.llm.usage import Usage
from app.settings import get_settings

from tests.test_llm_usage import _client, collect


def test_light_timeout_default_is_10_seconds_and_heavy_stays_30():
    fields = type(get_settings()).model_fields
    assert fields["groq_light_timeout_s"].default == 10.0
    assert fields["groq_timeout_s"].default == 30.0


def _slow_first(monkeypatch, delay: float):
    client, seen = _client(monkeypatch, [])

    async def fake_groq(model, messages, json_mode, max_tokens):
        seen.append(model)
        if len(seen) == 1:
            await asyncio.sleep(delay)          # the first model hangs
        return '{"intent": "purchase_request"}', Usage(20, 5, 25, 0)

    monkeypatch.setattr(client, "_call_groq", fake_groq)
    return client, seen


@pytest.mark.asyncio
async def test_a_slow_light_call_falls_back_to_the_next_model(monkeypatch):
    monkeypatch.setattr(get_settings(), "groq_light_timeout_s", 0.05)
    client, seen = _slow_first(monkeypatch, delay=1.0)
    rows = []
    async with collect(rows):
        with usage.step("classify"):
            result = await client.complete([{"role": "user", "content": "q"}], tier="light", json_mode=True)
    s = get_settings()
    assert seen == [s.groq_light_model, s.groq_heavy_model]          # 20b timed out -> 120b answered
    assert result.model == f"groq:{s.groq_heavy_model}"
    assert [(r.model, r.success) for r in rows] == [(s.groq_light_model, False), (s.groq_heavy_model, True)]
    assert rows[0].latency_ms < 1000                                  # cut at the timeout, not after the sleep


@pytest.mark.asyncio
async def test_the_heavy_tier_is_not_cut_by_the_light_timeout(monkeypatch):
    monkeypatch.setattr(get_settings(), "groq_light_timeout_s", 0.05)
    client, seen = _slow_first(monkeypatch, delay=0.2)
    result = await client.complete([{"role": "user", "content": "q"}], tier="heavy")
    assert seen == [get_settings().groq_heavy_model] and result.text
