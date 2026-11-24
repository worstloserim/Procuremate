"""User and role administration (design: Identity > Endpoints, admin)."""
import asyncio
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import passwords
from app.events.publisher import publish
from app.models import RefreshToken, Role, User, UserRole
from app.settings import get_settings


class AdminError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _roles_by_key(session: AsyncSession, keys: list[str]) -> dict[str, Role]:
    found = {r.role_key: r for r in (await session.scalars(select(Role).where(Role.role_key.in_(keys)))).all()}
    missing = sorted(set(keys) - found.keys())
    if missing:
        raise AdminError(422, "unknown_role", f"Unknown roles: {', '.join(missing)}")
    return found


async def create_user(
    session: AsyncSession,
    *,
    email: str,
    full_name: str,
    password: str,
    role_keys: list[str],
    department: str | None = None,
    job_title: str | None = None,
    actor_id: uuid.UUID | None = None,
) -> User:
    """User + roles + audit events. Does not commit (the caller does)."""
    settings = get_settings()
    email = email.strip().lower()
    if len(password) < settings.min_password_length:
        raise AdminError(422, "weak_password",
                         f"Password must be at least {settings.min_password_length} characters.")
    if not role_keys:
        raise AdminError(422, "no_roles", "Give at least one role.")
    if await session.scalar(select(User.id).where(func.lower(User.email) == email)):
        raise AdminError(409, "email_exists", f"{email} already exists.")
    roles = await _roles_by_key(session, role_keys)

    user = User(
        full_name=full_name.strip(), email=email, department=department or None,
        job_title=job_title or None, password_hash=await asyncio.to_thread(passwords.hash, password),
    )
    session.add(user)
    await session.flush()
    for key in sorted(set(role_keys)):
        session.add(UserRole(user_id=user.id, role_id=roles[key].id, assigned_by=actor_id))
        publish(session, "role.granted", user_id=str(user.id), role_key=key,
                granted_by=str(actor_id) if actor_id else "cli")
    await session.flush()
    return user


async def get_user(session: AsyncSession, user_id: uuid.UUID) -> User:
    user = await session.get(User, user_id)
    if user is None:
        raise AdminError(404, "not_found", "User not found.")
    return user


async def active_role_rows(session: AsyncSession, user_id: uuid.UUID, now: datetime | None = None):
    now = now or _now()
    rows = await session.execute(
        select(Role.role_key, UserRole.scope_type, UserRole.expires_at, UserRole.assigned_at)
        .select_from(UserRole)
        .join(Role, Role.id == UserRole.role_id)
        .where(UserRole.user_id == user_id, UserRole.revoked_at.is_(None),
               or_(UserRole.expires_at.is_(None), UserRole.expires_at > now))
        .order_by(Role.role_key)
    )
    return [
        {"role": r.role_key, "scope": r.scope_type,
         "expires_at": r.expires_at.isoformat() if r.expires_at else None,
         "assigned_at": r.assigned_at.isoformat()}
        for r in rows
    ]


async def _active_reports(session: AsyncSession, user_id: uuid.UUID, *, partner_only: bool) -> int:
    """How many active users name this user as manager (unless partner_only) or partner."""
    links = [User.reporting_partner_id == user_id]
    if not partner_only:
        links.append(User.reporting_manager_id == user_id)
    return await session.scalar(
        select(func.count()).select_from(User).where(User.is_active.is_(True), or_(*links))
    )


async def revoke_all_refresh_tokens(session: AsyncSession, user_id: uuid.UUID) -> None:
    await session.execute(
        update(RefreshToken)
        .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=_now())
    )


async def set_active(
    session: AsyncSession, user_id: uuid.UUID, active: bool, actor_id: uuid.UUID
) -> User:
    if user_id == actor_id and not active:
        raise AdminError(422, "cannot_disable_self", "You cannot disable your own account.")
    user = await get_user(session, user_id)
    if not active and await _active_reports(session, user.id, partner_only=False):
        raise AdminError(409, "in_use",
                         "Other active users have this person as manager or partner. Move them first.")
    user.is_active = active
    if active:
        user.failed_login_count = 0
        user.locked_until = None
        publish(session, "user.enabled", user_id=str(user.id), actor_id=str(actor_id))
    else:
        # Design: disabling ends every login session; the access token dies within 15 minutes.
        await revoke_all_refresh_tokens(session, user.id)
        publish(session, "user.disabled", user_id=str(user.id), actor_id=str(actor_id))
    await session.flush()
    return user


async def grant_role(
    session: AsyncSession, user_id: uuid.UUID, role_key: str, actor_id: uuid.UUID,
    expires_at: datetime | None = None,
) -> None:
    user = await get_user(session, user_id)
    if expires_at is not None and expires_at <= _now():
        raise AdminError(422, "bad_expiry", "Expiry must be in the future.")
    role = (await _roles_by_key(session, [role_key]))[role_key]
    if role_key == "partner" and user.reporting_partner_id is not None:
        raise AdminError(422, "partner_has_partner",
                         "A partner is the top of the hierarchy. Clear this user's partner first.")
    active = await session.scalar(
        select(UserRole.id).where(UserRole.user_id == user_id, UserRole.role_id == role.id,
                                  UserRole.revoked_at.is_(None),
                                  or_(UserRole.expires_at.is_(None), UserRole.expires_at > _now()))
    )
    if active:
        raise AdminError(409, "role_exists", f"The user already has {role_key}.")
    session.add(UserRole(user_id=user_id, role_id=role.id, assigned_by=actor_id, expires_at=expires_at))
    publish(session, "role.granted", user_id=str(user_id), role_key=role_key, granted_by=str(actor_id))
    await session.flush()


async def revoke_role(
    session: AsyncSession, user_id: uuid.UUID, role_key: str, actor_id: uuid.UUID
) -> None:
    if user_id == actor_id and role_key == "finance_admin":
        raise AdminError(422, "cannot_revoke_own_admin", "You cannot remove your own admin role.")
    role = (await _roles_by_key(session, [role_key]))[role_key]
    if role_key == "partner" and await _active_reports(session, user_id, partner_only=True):
        raise AdminError(409, "partner_in_use",
                         "Active users still have this person as their partner. Move them first.")
    result = await session.execute(
        update(UserRole)
        .where(UserRole.user_id == user_id, UserRole.role_id == role.id, UserRole.revoked_at.is_(None))
        .values(revoked_at=func.now())
    )
    if result.rowcount == 0:
        raise AdminError(404, "role_not_found", f"The user does not have {role_key}.")
    publish(session, "role.revoked", user_id=str(user_id), role_key=role_key, revoked_by=str(actor_id))
    await session.flush()
