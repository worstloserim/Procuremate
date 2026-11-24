"""Live pipeline progress for the streaming endpoint (/v1/chat/stream).

Only the NAME of each step is sent, never the model's words: the answer is shown only after
output_validate has checked it (design: evidence gate).

How: the streaming endpoint puts an asyncio.Queue in a ContextVar. Every pipeline node is wrapped
in graph._timed, which calls step_started / step_finished. With no queue (normal /v1/chat) nothing happens.
"""
import asyncio
from contextvars import ContextVar

_listener: ContextVar[asyncio.Queue | None] = ContextVar("pipeline_step_listener", default=None)

# What the employee sees while a step runs.
LABELS = {
    "input_guard": "Checking your question",
    "contextualize": "Understanding the conversation",
    "classify": "Understanding what you need",
    "about_me": "Looking up your profile",
    "purchase": "Working on your purchase request",
    "p2p_status": "Looking up your purchase requests",
    "p2p_projects": "Looking up your projects",
    "cache_lookup": "Looking for a saved answer",
    "cache_validate": "Confirming the saved answer is still current",
    "retrieve": "Searching the finance documents you can access",
    "evidence_check": "Checking the evidence",
    "generate": "Writing the answer",
    "output_validate": "Checking every amount against the sources",
    "cache_store": "Saving the answer",
    "respond": "Preparing the reply",
}


def listen(queue: asyncio.Queue):
    """Start sending step events to this queue. Returns a token for stop_listening."""
    return _listener.set(queue)


def stop_listening(token) -> None:
    _listener.reset(token)


def step_started(step: str) -> None:
    queue = _listener.get()
    if queue is not None:
        queue.put_nowait({"type": "step", "step": step, "label": LABELS.get(step, step), "state": "running"})


def step_finished(step: str, ms: int, result: str) -> None:
    queue = _listener.get()
    if queue is not None:
        queue.put_nowait({"type": "step", "step": step, "label": LABELS.get(step, step),
                          "state": "done", "ms": ms, "result": result})
