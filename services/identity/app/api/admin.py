"""Admin APIs (finance_admin only)."""
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Response, status
from ff_auth import UserPrincipal
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.local_auth import auth
from app.db import get_session
from app.models import User
from app.services import admin_service, hierarchy_service
from app.services.admin_service import AdminError

router = APIRouter(prefix="/admin/users", tags=["admin"])
admin_only = auth.require_role("finance_admin")
# P2P_DESIGN section 2: the data admin maintains the hierarchy; finance_admin manages users anyway.
hierarchy_editor = auth.require_role("data_admin", "finance_admin")


class CreateUserRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    full_name: str = Field(min_length=1, max_length=150)
    password: str = Field(min_length=1, max_length=256)
    roles: list[str] = Field(min_length=1, max_length=10)
    department: str | None = Field(default=None, max_length=100)
    job_title: str | None = Field(default=None, max_length=100)


class GrantRoleRequest(BaseModel):
    role: str = Field(min_length=2, max_length=50)
    expires_at: datetime | None = None


class HierarchyRequest(BaseModel):
    """Leave a field out to keep it; send null to clear it."""

    reporting_manager_id: uuid.UUID | None = None
    reporting_partner_id: uuid.UUID | None = None


async def _user_view(session: AsyncSession, user: User) -> dict:
    return {
        "id": str(user.id), "email": user.email, "full_name": user.full_name,
        "department": user.department, "is_active": user.is_active,
        "locked": bool(user.locked_until), "roles": await admin_service.active_role_rows(session, user.id),
        "last_login_at": user.last_login_at.isoformat() if user.last_login_at else None,
        "reporting_manager_id": str(user.reporting_manager_id) if user.reporting_manager_id else None,
        "reporting_partner_id": str(user.reporting_partner_id) if user.reporting_partner_id else None,
    }


@router.get("")
async def list_users(
    admin: UserPrincipal = Depends(admin_only), session: AsyncSession = Depends(get_session)
) -> dict:
    users = (await session.scalars(select(User).order_by(User.created_at))).all()
    return {"users": [await _user_view(session, u) for u in users]}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_user(
    body: CreateUserRequest,
    admin: UserPrincipal = Depends(admin_only),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await admin_service.create_user(
        session, email=body.email, full_name=body.full_name, password=body.password,
        role_keys=body.roles, department=body.department, job_title=body.job_title,
        actor_id=admin.user_id,
    )
    await session.commit()
    return await _user_view(session, user)


@router.post("/{user_id}/disable")
async def disable_user(
    user_id: uuid.UUID, admin: UserPrincipal = Depends(admin_only),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await admin_service.set_active(session, user_id, False, admin.user_id)
    await session.commit()
    return await _user_view(session, user)


@router.post("/{user_id}/enable")
async def enable_user(
    user_id: uuid.UUID, admin: UserPrincipal = Depends(admin_only),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await admin_service.set_active(session, user_id, True, admin.user_id)
    await session.commit()
    return await _user_view(session, user)


@router.post("/{user_id}/roles", status_code=status.HTTP_201_CREATED)
async def grant_role(
    user_id: uuid.UUID, body: GrantRoleRequest, admin: UserPrincipal = Depends(admin_only),
    session: AsyncSession = Depends(get_session),
) -> dict:
    await admin_service.grant_role(session, user_id, body.role, admin.user_id, body.expires_at)
    await session.commit()
    return await _user_view(session, await admin_service.get_user(session, user_id))


@router.put("/{user_id}/hierarchy")
async def set_hierarchy(
    user_id: uuid.UUID, body: HierarchyRequest, editor: UserPrincipal = Depends(hierarchy_editor),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if user_id == editor.user_id:
        raise AdminError(403, "self_edit_forbidden", "You cannot change your own manager or partner.")
    given = body.model_fields_set  # tells "left out" (keep) apart from null (clear)
    user = await hierarchy_service.set_hierarchy(
        session, user_id,
        manager_id=body.reporting_manager_id if "reporting_manager_id" in given else hierarchy_service.UNSET,
        partner_id=body.reporting_partner_id if "reporting_partner_id" in given else hierarchy_service.UNSET,
        actor_id=editor.user_id,
    )
    await session.commit()
    return {**await _user_view(session, user), **await hierarchy_service.hierarchy_view(session, user)}


@router.delete("/{user_id}/roles/{role_key}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_role(
    user_id: uuid.UUID, role_key: str, admin: UserPrincipal = Depends(admin_only),
    session: AsyncSession = Depends(get_session),
) -> Response:
    await admin_service.revoke_role(session, user_id, role_key, admin.user_id)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
