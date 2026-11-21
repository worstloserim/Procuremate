"""Login aur refresh ke baad token pair banana."""
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tokens import create_access_token
from app.models import User
from app.repositories import refresh_tokens as refresh_repo
from app.repositories.roles import ActiveRole
from app.settings import get_settings


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str  # asli token: sirf ek baar, seedha user ko
    expires_in: int     # access token kitne second chalega


def new_refresh_token() -> str:
    """256-bit random. Guess karna namumkin."""
    return secrets.token_urlsafe(32)


def hash_refresh_token(raw: str) -> str:
    """SHA-256. Same token ka hash hamesha same, isliye DB mein dhoondh sakte hain."""
    return hashlib.sha256(raw.encode()).hexdigest()


def token_roles(roles: list[ActiveRole]) -> list[dict[str, str]]:
    """DB ke roles → token ka format (design: {"role": ..., "scope": ...})."""
    return [{"role": r.role_key, "scope": r.scope_type} for r in roles]


async def issue_pair(
    session: AsyncSession,
    user: User,
    roles: list[ActiveRole],
    *,
    family_id: uuid.UUID,
    now: datetime | None = None,
) -> TokenPair:
    """Access token + refresh token. Refresh ka sirf hash DB mein. Commit bulane wala karega."""
    settings = get_settings()
    now = now or datetime.now(timezone.utc)

    access = create_access_token(
        user_id=user.id,
        email=user.email,
        department=user.department,
        roles=token_roles(roles),
        now=now,
    )

    raw_refresh = new_refresh_token()
    await refresh_repo.create(
        session,
        user_id=user.id,
        family_id=family_id,
        token_hash=hash_refresh_token(raw_refresh),
        expires_at=now + timedelta(days=settings.refresh_token_days),
    )

    return TokenPair(
        access_token=access,
        refresh_token=raw_refresh,
        expires_in=settings.access_token_minutes * 60,
    )