"""Views for the signed-in user (docs/P2P_DESIGN.md section 8 "Profile and partner views", "My tickets").

GET /my/projects: a partner sees ONLY their own projects (owner = the user id in their verified token),
with project code, status and task codes. No budget for now (owner decision Q1, 24 Nov).
GET /my/tickets (P1.4): any signed-in user sees their own RT tickets with customer notes only (section 12:
work notes are never shown to the requester). The Chat service calls it with the employee's own token.
"""
from fastapi import APIRouter, Depends
from ff_auth import UserPrincipal
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import auth
from app.db import get_session
from app.masterdata import service as S
from app.tickets import views as V

router = APIRouter(prefix="/my", tags=["partner"])


@router.get("/projects")
async def my_projects(user: UserPrincipal = Depends(auth.require_role("partner")),
                      session: AsyncSession = Depends(get_session)) -> dict:
    return {"projects": await S.my_projects(session, user.user_id)}


@router.get("/tickets")
async def my_tickets(user: UserPrincipal = Depends(auth.current_user),
                     session: AsyncSession = Depends(get_session)) -> dict:
    return {"tickets": await V.my_tickets(session, user.user_id)}
