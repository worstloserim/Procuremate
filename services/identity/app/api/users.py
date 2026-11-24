from fastapi import APIRouter, Depends
from ff_auth import UserPrincipal
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.local_auth import auth
from app.db import get_session
from app.services import admin_service, hierarchy_service

router = APIRouter(tags=["users"])


@router.get("/users/me")
async def me(
    user: UserPrincipal = Depends(auth.current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    row = await admin_service.get_user(session, user.user_id)
    return {
        "id": str(row.id), "email": row.email, "full_name": row.full_name,
        "department": row.department, "job_title": row.job_title,
        "roles": await admin_service.active_role_rows(session, row.id),
        # P2P_DESIGN section 8 "My profile": manager and partner names
        **await hierarchy_service.hierarchy_view(session, row),
    }
