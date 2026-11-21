import uuid
from datetime import datetime, timedelta

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User

async def get_by_email(session: AsyncSession, email: str) -> User | None:
    """Email se user. Bade-chhote akshar ka fark nahi (uq_users_email_lower index)."""
    normalized = email.strip().lower()
    return await session.scalar(select(User).where(func.lower(User.email) == normalized))


async def get(session: AsyncSession, user_id: uuid.UUID) -> User | None:
    """ID se user. Refresh ke waqt kaam aayega."""
    return await session.get(User, user_id)

async def register_failure(
    session: AsyncSession,
    user: User,
    *,
    now: datetime,
    max_failed: int,
    lock_minutes: int,
) -> bool:
    """Galat password: ginti +1. max_failed pe pahunche toh lock lagao aur ginti 0.
    Lock laga toh True. Ek hi SQL UPDATE, taaki do galat login ek saath aayein tab bhi ginti sahi rahe.
    """
    reaches_limit = User.failed_login_count + 1 >= max_failed
    locked_until = await session.scalar(
        update(User)
        .where(User.id == user.id)
        .values(
            failed_login_count=case((reaches_limit, 0), else_=User.failed_login_count + 1),
            locked_until=case(
                (reaches_limit, now + timedelta(minutes=lock_minutes)), else_=User.locked_until
            ),
        )
        .returning(User.locked_until)
    )
    await session.refresh(user, ["failed_login_count", "locked_until"])
    return locked_until is not None and locked_until > now


async def reset_failures(session: AsyncSession, user: User, *, now: datetime) -> None:
    """Sahi login: ginti 0, lock hatao, aakhri login ka time likho."""
    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = now
    await session.flush()