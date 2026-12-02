"""Conversation memory (design: summary every 12 messages, memory shared across a user's chats).

- recent turns: the last few messages of this chat, as they were
- summary: the latest summary of this chat
- related: summaries from the user's OTHER chats that are close in meaning to the question
Memory helps the model understand the question. It is never a source of facts for the answer.
"""
import logging
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.llm import usage
from app.llm.embeddings import MemoryEmbedder, to_pgvector
from app.llm.provider import AllModelsFailed, LLMClient
from app.models import ROLE_RANK, ConversationSummary, Message
from app.pipeline.prompts import SUMMARY_SYSTEM
from app.settings import get_settings

log = logging.getLogger("chat.memory")

RELATED = text(
    """
    SELECT content, 1 - (embedding <=> CAST(CAST(:qvec AS text) AS vector)) AS similarity
    FROM conversation_summaries
    WHERE user_id = :user_id AND conversation_id <> :conversation_id AND embedding IS NOT NULL
    ORDER BY embedding <=> CAST(CAST(:qvec AS text) AS vector)
    LIMIT 3
    """
)
INSERT_SUMMARY = text(
    """
    INSERT INTO conversation_summaries (conversation_id, user_id, content, message_count, embedding)
    VALUES (:conversation_id, :user_id, :content, :message_count,
            CAST(CAST(:embedding AS text) AS vector))
    """
)


async def recent_turns(session: AsyncSession, conversation_id: uuid.UUID, limit: int) -> list[dict]:
    rows = (await session.scalars(
        select(Message).where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.desc(), ROLE_RANK.desc()).limit(limit)
    )).all()
    return [{"role": m.role, "content": m.content} for m in reversed(rows)
            if m.content != "[blocked message]"]


async def open_p2p_step(session: AsyncSession, conversation_id: uuid.UUID) -> dict | None:
    """The purchase step the bot left open on its LAST answer in this chat (c0005), or None.
    Only the last answer counts: once the bot answered something else, the dialog is over."""
    return await session.scalar(
        select(Message.p2p_step).where(Message.conversation_id == conversation_id, Message.role == "assistant")
        .order_by(Message.created_at.desc()).limit(1)
    )


# ---------------------------------------------------------------- earlier purchase drafts (owner decisions 2 Dec)
P2P_SCAN_LIMIT = 50                               # newest steps of this user looked at, at most
STEP_IS_OBJECT = text("jsonb_typeof(messages.p2p_step) = 'object'")   # a saved "no open step" may be JSON null


def _reusable(step: dict) -> bool:
    """A draft with enough to order again: an item (catalogue, or named for procurement) and a quantity."""
    if not step.get("quantity"):
        return False
    return bool(step.get("item_code") or (step.get("source") == "non_catalogue" and step.get("item_name")))


REUSED_KEYS = ("request_id", "item_code", "item_name", "quantity", "need_by", "delivery_location",
               "lead_time_days", "source", "specification", "spec_given")


def pick_reusable(steps: list[tuple[dict, object]]) -> dict | None:
    """steps: (p2p_step, created_at) of ONE user, newest first. The newest draft that was never raised and never
    started again; its latest state wins (it is met first). A raised step marks its request (and the request it
    was reused from) as done; a newer draft marks the request it was reused from as done (each order once)."""
    done: set = set()
    for step, at in steps:
        if not isinstance(step, dict):
            continue
        if step.get("reused_from"):
            done.add(step["reused_from"])
        if step.get("step") == "raised":
            done.add(step.get("request_id"))
            continue
        if step.get("request_id") in done or not _reusable(step):
            continue
        earlier = {k: step.get(k) for k in REUSED_KEYS if step.get(k) is not None}
        earlier["at"] = at.isoformat() if hasattr(at, "isoformat") else str(at)
        return earlier
    return None


class P2PDrafts:
    """The requester's OWN earlier purchase steps (Chat's messages.p2p_step, filtered by the verified user id).
    Nothing is read until the purchase node asks (owner change a: a policy question gets no extra query)."""

    def __init__(self, session: AsyncSession, user_id: uuid.UUID, days: int) -> None:
        self.session, self.user_id, self.days = session, user_id, days

    def _mine(self):
        return (Message.user_id == self.user_id, Message.role == "assistant", STEP_IS_OBJECT)

    async def earlier(self, now=None) -> dict | None:
        from datetime import datetime, timedelta, timezone
        now = now or datetime.now(timezone.utc)
        rows = (await self.session.execute(
            select(Message.p2p_step, Message.created_at)
            .where(*self._mine(), Message.created_at >= now - timedelta(days=self.days))
            .order_by(Message.created_at.desc()).limit(P2P_SCAN_LIMIT))).all()
        return pick_reusable([(step, at) for step, at in rows])

    async def reused_elsewhere(self, request_id: str) -> bool:
        """Owner change b: was this draft started again later (a newer step points to it with reused_from)?"""
        found = await self.session.scalar(
            select(Message.id).where(*self._mine(), Message.p2p_step["reused_from"].astext == request_id).limit(1))
        return found is not None


async def latest_summary(session: AsyncSession, conversation_id: uuid.UUID) -> ConversationSummary | None:
    return await session.scalar(
        select(ConversationSummary).where(ConversationSummary.conversation_id == conversation_id)
        .order_by(ConversationSummary.created_at.desc())
    )


async def related_memories(
    session: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID, question: str,
    embedder: MemoryEmbedder,
) -> list[str]:
    others = await session.scalar(
        select(func.count()).select_from(ConversationSummary)
        .where(ConversationSummary.user_id == user_id, ConversationSummary.conversation_id != conversation_id)
    )
    if not others:
        return []  # no other chats yet: skip the embedding call
    try:
        qvec = to_pgvector(await embedder.query(question))
    except Exception as error:
        log.warning("memory_embedding_failed", extra={"error_type": type(error).__name__})
        return []
    rows = (await session.execute(
        RELATED, {"qvec": qvec, "user_id": user_id, "conversation_id": conversation_id}
    )).mappings().all()
    minimum = get_settings().memory_min_similarity
    return [r["content"] for r in rows if r["similarity"] >= minimum]


async def build_memory(
    session: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID, question: str,
    embedder: MemoryEmbedder,
) -> tuple[list[dict], str]:
    s = get_settings()
    history = await recent_turns(session, conversation_id, s.recent_turns)
    parts = []
    summary = await latest_summary(session, conversation_id)
    if summary:
        parts.append("This chat so far:\n" + summary.content)
    related = await related_memories(session, user_id, conversation_id, question, embedder)
    if related:
        parts.append("From the employee's other chats:\n" + "\n".join(related))
    return history, "\n\n".join(parts)


async def summarize_if_needed(
    conversation_id: uuid.UUID, user_id: uuid.UUID, llm: LLMClient, embedder: MemoryEmbedder,
    *, role: str | None = None, request_id: str | None = None,
) -> None:
    """Runs after the reply is sent. Every SUMMARY_EVERY_MESSAGES new messages -> one new summary.
    Background work: its own usage context; its llm_usage rows are written in their own session."""
    async with usage.context(user_id, role, request_id):
        with usage.step("summarize"):
            await _summarize(conversation_id, user_id, llm, embedder)


async def _summarize(
    conversation_id: uuid.UUID, user_id: uuid.UUID, llm: LLMClient, embedder: MemoryEmbedder
) -> None:
    s = get_settings()
    async with SessionLocal() as session:
        total = await session.scalar(
            select(func.count()).select_from(Message).where(Message.conversation_id == conversation_id)
        )
        previous = await latest_summary(session, conversation_id)
        covered = previous.message_count if previous else 0
        if total - covered < s.summary_every_messages:
            return
        new_messages = (await session.scalars(
            select(Message).where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at, ROLE_RANK).offset(covered)
        )).all()
        transcript = "\n".join(f"{m.role}: {m.content[:600]}" for m in new_messages)
        earlier = f"Earlier summary:\n{previous.content}\n\n" if previous else ""
        try:
            result = await llm.complete(
                [{"role": "system", "content": SUMMARY_SYSTEM},
                 {"role": "user", "content": f"{earlier}New messages:\n{transcript}"}],
                tier="light", max_tokens=600,
            )
            vector = to_pgvector(await embedder.document(result.text))
        except (AllModelsFailed, Exception) as error:
            log.warning("summary_failed", extra={"error_type": type(error).__name__})
            return
        await session.execute(INSERT_SUMMARY, {
            "conversation_id": conversation_id, "user_id": user_id, "content": result.text,
            "message_count": total, "embedding": vector,
        })
        await session.commit()
        log.info("summary_saved", extra={"conversation_id": str(conversation_id), "messages": total})
