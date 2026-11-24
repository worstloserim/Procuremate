"""Reporting manager and reporting partner for each user (docs/P2P_DESIGN.md sections 2, 3, 8).

The hierarchy lives only in Identity. P2P reads it through /internal/users/{id}/hierarchy.
Rules: nobody is their own manager or partner; manager and partner must exist and be active;
the partner must hold the 'partner' role; a partner has no partner (top of the hierarchy);
the manager chain has no loops.
"""
import uuid

from sqlalchemy import or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.events.publisher import publish
from app.models import Role, User, UserRole
from app.services.admin_service import AdminError, _now, get_user

# One fixed key for every hierarchy write: two edits at the same time wait for each other,
# so the loop check always sees the other edit (no A -> B -> A by accident).
HIERARCHY_LOCK_KEY = 7_400_100_001
MAX_CHAIN_DEPTH = 50


class _Unset:
    """Marks "not given" so that None can mean "clear it"."""

    def __repr__(self) -> str:
        return "UNSET"


UNSET = _Unset()


async def has_active_role(session: AsyncSession, user_id: uuid.UUID, role_key: str) -> bool:
    found = await session.scalar(
        select(UserRole.id)
        .join(Role, Role.id == UserRole.role_id)
        .where(UserRole.user_id == user_id, Role.role_key == role_key, UserRole.revoked_at.is_(None),
               or_(UserRole.expires_at.is_(None), UserRole.expires_at > _now()))
        .limit(1)
    )
    return found is not None


async def active_users_with_role(session: AsyncSession, role_key: str) -> list[User]:
    """Active users holding an active grant of role_key (same rule as has_active_role), by name."""
    active_grant = (
        select(UserRole.user_id)
        .join(Role, Role.id == UserRole.role_id)
        .where(Role.role_key == role_key, UserRole.revoked_at.is_(None),
               or_(UserRole.expires_at.is_(None), UserRole.expires_at > _now()))
    )
    users = await session.scalars(
        select(User).where(User.is_active.is_(True), User.id.in_(active_grant)).order_by(User.full_name)
    )
    return list(users.all())


async def active_partners(session: AsyncSession) -> list[User]:
    """Active users holding an active 'partner' role, by name."""
    return await active_users_with_role(session, "partner")


async def _active_target(session: AsyncSession, target_id: uuid.UUID, what: str) -> User:
    target = await session.get(User, target_id)
    if target is None:
        raise AdminError(422, "not_found", f"The {what} was not found.")
    if not target.is_active:
        raise AdminError(422, "inactive", f"The {what} is disabled.")
    return target


async def _would_loop(session: AsyncSession, user_id: uuid.UUID, manager_id: uuid.UUID) -> bool:
    """Walk up from the new manager. Reaching the user again means a loop."""
    current: uuid.UUID | None = manager_id
    for _ in range(MAX_CHAIN_DEPTH):
        if current is None:
            return False
        if current == user_id:
            return True
        current = await session.scalar(select(User.reporting_manager_id).where(User.id == current))
    return True  # a chain this long is treated as broken


async def set_hierarchy(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    manager_id: uuid.UUID | None | _Unset = UNSET,
    partner_id: uuid.UUID | None | _Unset = UNSET,
    actor_id: uuid.UUID | None = None,
) -> User:
    """Change manager and/or partner. Writes user.hierarchy_changed. Does not commit."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": HIERARCHY_LOCK_KEY})
    user = await get_user(session, user_id)
    await session.refresh(user)  # read fresh values after waiting for the lock
    old_manager, old_partner = user.reporting_manager_id, user.reporting_partner_id

    if not isinstance(manager_id, _Unset) and manager_id is not None:
        if manager_id == user.id:
            raise AdminError(422, "self_reference", "A user cannot be their own manager.")
        await _active_target(session, manager_id, "manager")
        if await _would_loop(session, user.id, manager_id):
            raise AdminError(422, "manager_loop", "This manager would create a loop in the manager chain.")
        user.reporting_manager_id = manager_id
    elif manager_id is None:
        user.reporting_manager_id = None

    if not isinstance(partner_id, _Unset) and partner_id is not None:
        if partner_id == user.id:
            raise AdminError(422, "self_reference", "A user cannot be their own partner.")
        await _active_target(session, partner_id, "partner")
        if not await has_active_role(session, partner_id, "partner"):
            raise AdminError(422, "not_a_partner", "That person does not have the partner role.")
        if await has_active_role(session, user.id, "partner"):
            raise AdminError(422, "partner_has_partner", "A partner is the top of the hierarchy and has no partner.")
        user.reporting_partner_id = partner_id
    elif partner_id is None:
        user.reporting_partner_id = None

    publish(
        session, "user.hierarchy_changed",
        user_id=str(user.id),
        old_manager_id=_id(old_manager), new_manager_id=_id(user.reporting_manager_id),
        old_partner_id=_id(old_partner), new_partner_id=_id(user.reporting_partner_id),
        actor_id=str(actor_id) if actor_id else "cli",
    )
    await session.flush()
    return user


def _id(value: uuid.UUID | None) -> str | None:
    return str(value) if value else None


async def _person(session: AsyncSession, person_id: uuid.UUID | None) -> dict | None:
    if person_id is None:
        return None
    person = await session.get(User, person_id)
    if person is None:
        return None
    return {"id": str(person.id), "full_name": person.full_name, "email": person.email}


async def hierarchy_view(session: AsyncSession, user: User) -> dict:
    """Manager and partner names for the profile page and for P2P."""
    return {
        "reporting_manager": await _person(session, user.reporting_manager_id),
        "reporting_partner": await _person(session, user.reporting_partner_id),
        "is_partner": await has_active_role(session, user.id, "partner"),
    }
