"""Views for the signed-in user (docs/P2P_DESIGN.md section 8 "Profile and partner views", "My tickets").

GET /my/projects: a partner sees ONLY their own projects (owner = the user id in their verified token),
with project code, status and task codes. No budget for now (owner decision Q1, 24 Nov).
GET /my/tickets (P1.4): any signed-in user sees their own RT tickets with customer notes only (section 12:
work notes are never shown to the requester). The Chat service calls it with the employee's own token.
POST /my/tickets/{number}/confirm-cost | cancel (P1.7): the requester's answer after procurement found a vendor.
POST /my/tickets/{number}/delivery (P3.1): the requester's delivery answer (received_ok | damaged | wrong_item |
short_quantity). GET /my/tickets items carry "delivery" (what to answer; no amounts, no vendor).
"""
from typing import Literal

from fastapi import APIRouter, Depends, Query
from ff_auth import UserPrincipal
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.master_data import get_identity
from app.clients.identity import IdentityClient
from app.core.auth import auth
from app.db import get_session
from app.masterdata import service as S
from app.supervisor import delivery as DELIVERY
from app.supervisor import sourcing as SOURCING
from app.tickets import views as V
from app.tools.errors import commit_or_keep

router = APIRouter(prefix="/my", tags=["partner"])


@router.get("/projects")
async def my_projects(user: UserPrincipal = Depends(auth.require_role("partner")),
                      session: AsyncSession = Depends(get_session)) -> dict:
    return {"projects": await S.my_projects(session, user.user_id)}


@router.get("/tickets")
async def my_tickets(number: str | None = Query(default=None),
                     user: UserPrincipal = Depends(auth.current_user),
                     session: AsyncSession = Depends(get_session)) -> dict:
    # U1: number= searches only the caller's own tickets; not a number -> empty list (never an error)
    return {"tickets": await V.my_tickets(session, user.user_id, number=number)}


# P1.7: after procurement's "Vendor found" the requester confirms the cost (then partner approval) or cancels.
# The requester is always the user in the token; someone else's ticket answers 404.
@router.post("/tickets/{number}/confirm-cost")
async def confirm_cost(number: str, user: UserPrincipal = Depends(auth.current_user),
                       session: AsyncSession = Depends(get_session),
                       identity: IdentityClient = Depends(get_identity)) -> dict:
    return await commit_or_keep(session, SOURCING.confirm_cost(session, identity, user.user_id, number))


class DeliveryAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["received_ok", "damaged", "wrong_item", "short_quantity"]
    received_date: str | None = Field(default=None, max_length=10)      # YYYY-MM-DD, default today (IST)
    quantity_received: str | float | None = Field(default=None)
    description: str | None = Field(default=None, max_length=500)


# P3.1: the requester confirms the delivery. Only the ticket's own requester (manager or partner -> 404).
@router.post("/tickets/{number}/delivery")
async def confirm_delivery(number: str, body: DeliveryAnswer, user: UserPrincipal = Depends(auth.current_user),
                           session: AsyncSession = Depends(get_session),
                           identity: IdentityClient = Depends(get_identity)) -> dict:
    return await commit_or_keep(session, DELIVERY.confirm(session, identity, user.user_id, number,
                                                          body.model_dump()))


@router.post("/tickets/{number}/cancel")
async def cancel(number: str, user: UserPrincipal = Depends(auth.current_user),
                 session: AsyncSession = Depends(get_session),
                 identity: IdentityClient = Depends(get_identity)) -> dict:
    return await commit_or_keep(session, SOURCING.cancel(session, identity, user.user_id, number))
