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
