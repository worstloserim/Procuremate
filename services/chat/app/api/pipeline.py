"""P5 pipeline monitor endpoints (demo only; DESIGN.md section 11 "Pipeline monitor").

  GET /admin/pipeline/graph    nodes and edges of the compiled chat graph (get_graph()), with each node's type
  GET /admin/pipeline/stream   Server-Sent Events: every step event from the Redis channel, filtered per viewer

Both: 404 while PIPELINE_VIEW_ENABLED is off (checked before the token), then the normal RS256 token check and the
roles finance_admin, data_admin or finance_support_agent. The page reads the stream with fetch() and an
Authorization header (EventSource cannot send one, and a token in the URL would land in the gateway logs).
The gateway route is /api/chat/admin/pipeline/... (the existing /api/chat/ block, unbuffered for SSE).
The stream ends when the token expires; the page then reconnects with its current token.
"""
import asyncio
import json
import logging
import time

import jwt
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from ff_auth import UserPrincipal
from ff_observability import pipeline_events

from app.core import wiring
from app.core.auth import auth
from app.pipeline import monitor
from app.settings import get_settings

router = APIRouter(tags=["pipeline"])
log = logging.getLogger("chat.pipeline_monitor")

FALLBACK_LIFETIME_S = 900          # a token whose exp cannot be read (tests): the stream ends after 15 minutes
_open = 0                          # open streams in this process


def require_enabled() -> None:
    if not get_settings().pipeline_view_enabled:
        raise HTTPException(404, "Not Found")


def token_expiry(token: str) -> float:
    """exp of the already verified token (ff_auth checked signature, exp, iss and aud)."""
    try:
        return float(jwt.decode(token, options={"verify_signature": False})["exp"])
    except Exception:
        return time.time() + FALLBACK_LIFETIME_S


async def open_subscription(redis_url: str):
    """One Redis connection per open stream, subscribed to the monitor channel. Tests replace this function."""
    import redis.asyncio as redis
    client = redis.from_url(redis_url, socket_connect_timeout=2.0)
    pubsub = client.pubsub()
    try:
        await pubsub.subscribe(pipeline_events.CHANNEL)
    except Exception:
        await client.aclose()
        raise
    return Subscription(client, pubsub)


class Subscription:
    def __init__(self, client, pubsub) -> None:
        self.client, self.pubsub = client, pubsub

    async def next_event(self, timeout: float) -> dict | None:
        message = await self.pubsub.get_message(ignore_subscribe_messages=True, timeout=timeout)
        if not message or message.get("type") != "message":
            return None
        try:
            data = message["data"]
            return json.loads(data.decode() if isinstance(data, bytes) else data)
        except (ValueError, AttributeError):
            return None

    async def close(self) -> None:
        try:
            await self.pubsub.aclose()
            await self.client.aclose()
        except Exception:
            pass


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@router.get("/admin/pipeline/graph")
async def pipeline_graph(
    _on: None = Depends(require_enabled),
    user: UserPrincipal = Depends(auth.require_role(*monitor.STREAM_ROLES)),
) -> dict:
    s = get_settings()
    return {**monitor.graph_shape(wiring.pipeline.graph), "min_score": s.min_score,
            "can_see_facts": bool(user.role_keys & monitor.FACTS_ROLES)}


@router.get("/admin/pipeline/stream")
async def pipeline_stream(
    _on: None = Depends(require_enabled),
    user: UserPrincipal = Depends(auth.require_role(*monitor.STREAM_ROLES)),
) -> StreamingResponse:
    global _open
    s = get_settings()
    if _open >= s.pipeline_stream_max:
        raise HTTPException(429, "Too many monitor windows are open. Close one and try again.")
    try:
        subscription = await open_subscription(s.redis_url)
    except Exception as error:
        log.warning("pipeline_stream_unavailable", extra={"error_type": type(error).__name__})
        raise HTTPException(503, "Live events are unavailable right now (Redis).")
    roles, expires_at = user.role_keys, token_expiry(user.token)
    _open += 1
    log.info("pipeline_stream_opened", extra={"user_id": str(user.user_id), "open_streams": _open})

    async def events():
        global _open
        sent = 0
        try:
            yield _sse({"type": "ready", "can_see_facts": bool(roles & monitor.FACTS_ROLES)})
            beat = time.monotonic()
            while True:
                if time.time() >= expires_at:
                    yield _sse({"type": "expired"})
                    break
                try:
                    event = await subscription.next_event(timeout=1.0)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    log.warning("pipeline_stream_lost", extra={"error_type": type(error).__name__})
                    yield _sse({"type": "error", "message": "Live events stopped (Redis). Reconnecting..."})
                    break
                if event:
                    sent += 1
                    beat = time.monotonic()
                    yield _sse({"type": "step", **monitor.for_viewer(event, roles)})
                elif time.monotonic() - beat >= s.pipeline_stream_heartbeat_s:
                    beat = time.monotonic()
                    yield ": ping\n\n"
        finally:
            _open -= 1
            await subscription.close()
            log.info("pipeline_stream_closed", extra={"user_id": str(user.user_id), "events": sent})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"})
