"""Login, refresh, logout ka dimaag (design: Identity > Login and refresh)."""
import asyncio
import uuid
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import passwords
from app.events.publisher import publish
from app.models import User
from app.repositories import refresh_tokens as refresh_repo
from app.repositories import roles as roles_repo
from app.repositories import users as users_repo
from app.services import token_service
from app.services.token_service import TokenPair, hash_refresh_token
from app.settings import get_settings


class InvalidCredentials(Exception):
    """Har 'na' ka ek hi jawab: galat email, galat password, band ya locked account."""


class InvalidToken(Exception):
    """Refresh token galat, expire, band, ya chori ka shak."""


async def _reject(session: AsyncSession, reason: str, user: User | None = None) -> None:
    """Asli check jitna hi kaam karo, event likho, commit, phir mana karo."""
    await asyncio.to_thread(passwords.dummy_verify)
    payload = {"reason": reason}
    if user is not None:
        payload["user_id"] = str(user.id)
    publish(session, "user.login_failed", **payload)
    await session.commit()
    raise InvalidCredentials()


async def login(
    session: AsyncSession, email: str, password: str, *, now: datetime | None = None
) -> TokenPair:
    settings = get_settings()
    now = now or datetime.now(timezone.utc)

    user = await users_repo.get_by_email(session, email)
    if user is None:
        await _reject(session, "unknown_email")
    if not user.is_active:
        await _reject(session, "inactive", user)
    if user.locked_until and user.locked_until > now:
        await _reject(session, "locked", user)
    if user.password_hash is None:
        await _reject(session, "no_local_password", user)

    ok = await asyncio.to_thread(passwords.verify, user.password_hash, password)
    if not ok:
        locked = await users_repo.register_failure(
            session, user, now=now,
            max_failed=settings.max_failed_logins, lock_minutes=settings.lock_minutes,
        )
        publish(session, "user.login_failed", user_id=str(user.id), reason="wrong_password")
        if locked:
            publish(session, "user.locked", user_id=str(user.id), until=user.locked_until.isoformat())
        await session.commit()
        raise InvalidCredentials()

    if passwords.needs_rehash(user.password_hash):
        user.password_hash = await asyncio.to_thread(passwords.hash, password)
    await users_repo.reset_failures(session, user, now=now)
    roles = await roles_repo.active_roles(session, user.id, now=now)
    pair = await token_service.issue_pair(session, user, roles, family_id=uuid.uuid4(), now=now)
    publish(session, "user.login_succeeded", user_id=str(user.id))
    await session.commit()
    return pair


async def refresh(session: AsyncSession, raw_token: str, *, now: datetime | None = None) -> TokenPair:
    now = now or datetime.now(timezone.utc)
    row = await refresh_repo.get_by_hash(session, hash_refresh_token(raw_token), for_update=True)
    if row is None or row.revoked_at is not None or row.expires_at <= now:
        raise InvalidToken()

    if row.used_at is not None:
        # Purana token wapas aaya: shayad chori. Poori family band.
        await refresh_repo.revoke_family(session, row.family_id, now=now)
        publish(session, "token.reuse_detected", user_id=str(row.user_id))
        await session.commit()
        raise InvalidToken()

    user = await users_repo.get(session, row.user_id)
    if user is None or not user.is_active:
        raise InvalidToken()

    await refresh_repo.mark_used(session, row, now=now)
    roles = await roles_repo.active_roles(session, user.id, now=now)  # roles taaze padho
    pair = await token_service.issue_pair(session, user, roles, family_id=row.family_id, now=now)
    await session.commit()
    return pair


async def logout(session: AsyncSession, raw_token: str, *, now: datetime | None = None) -> None:
    """Token ki poori family band. Galat token pe bhi chupchaap 204 (kuch pata na chale)."""
    now = now or datetime.now(timezone.utc)
    row = await refresh_repo.get_by_hash(session, hash_refresh_token(raw_token))
    if row is None or row.revoked_at is not None:
        return
    await refresh_repo.revoke_family(session, row.family_id, now=now)
    publish(session, "user.logout", user_id=str(row.user_id))
    await session.commit()