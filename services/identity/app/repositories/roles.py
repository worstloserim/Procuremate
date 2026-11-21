"""Roles ka clerk: kis user ke paas abhi kaunse roles chalu hain."""
import uuid
from datetime import datetime, timezone
from typing import NamedTuple

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Role, UserRole


class ActiveRole(NamedTuple):
    role_key: str
    scope_type: str
    scope_department: str | None


async def active_roles(
    session: AsyncSession, user_id: uuid.UUID, now: datetime | None = None
) -> list[ActiveRole]:
    """Sirf chalu roles: revoke nahi hue, aur expire nahi hue. role_key ke order mein."""
    now = now or datetime.now(timezone.utc)
    rows = await session.execute(
        select(Role.role_key, UserRole.scope_type, UserRole.scope_department)
        .select_from(UserRole)
        .join(Role, Role.id == UserRole.role_id)
        .where(
            UserRole.user_id == user_id,
            UserRole.revoked_at.is_(None),
            or_(UserRole.expires_at.is_(None), UserRole.expires_at > now),
        )
        .order_by(Role.role_key)
    )
    return [ActiveRole(*row) for row in rows]