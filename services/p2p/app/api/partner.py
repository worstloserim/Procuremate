"""Partner views (docs/P2P_DESIGN.md section 8 "Profile and partner views").

GET /my/projects: a partner sees ONLY their own projects (owner = the user id in their verified token),
with project code, status and task codes. No budget for now (owner decision Q1, 24 Nov).
"""
from fastapi import APIRouter, Depends
from ff_auth import UserPrincipal
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import auth
from app.db import get_session
from app.masterdata import service as S

router = APIRouter(prefix="/my", tags=["partner"])


@router.get("/projects")
async def my_projects(user: UserPrincipal = Depends(auth.require_role("partner")),
                      session: AsyncSession = Depends(get_session)) -> dict:
    return {"projects": await S.my_projects(session, user.user_id)}
