"""Approvals tab for partners (docs/P2P_DESIGN.md sections 4 stage 5, 8, 12; Batch P1.6).

  GET  /approvals?state=pending|decided         the partner's OWN approvals only (owner = user in the token)
  POST /approvals/{ticket_number}/approve       approve (also a self-approval on the partner's own project)
  POST /approvals/{ticket_number}/reject        reject; {"reason": "..."} is required and goes to the requester

Section 12: an approval counts only from the partner's own login, so these routes take the user from the verified
token, never from the body. Identity is asked again at the click (app/supervisor/approval.py decide()).
Through the gateway the path is /api/p2p/approvals/...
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
from app.supervisor import approval as A
from app.tools.errors import commit_or_keep

router = APIRouter(prefix="/approvals", tags=["approvals"])
partner_only = auth.require_role("partner")


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RejectBody(Body):
    reason: str = Field(max_length=A.MAX_REASON)


@router.get("")
async def my_approvals(state: Literal["pending", "decided"] = "pending",
                       number: str | None = Query(default=None),
                       user: UserPrincipal = Depends(partner_only),
                       session: AsyncSession = Depends(get_session)) -> dict:
    # U1: number= searches only the partner's own approvals in that state; not a number -> empty list
    return {"approvals": await A.list_for_partner(session, user.user_id, state, number=number)}


@router.post("/{ticket_number}/approve")
async def approve(ticket_number: str, user: UserPrincipal = Depends(partner_only),
                  session: AsyncSession = Depends(get_session),
                  identity: IdentityClient = Depends(get_identity)) -> dict:
    return await commit_or_keep(session, A.decide(session, identity, user.user_id, ticket_number, A.APPROVE))


@router.post("/{ticket_number}/reject")
async def reject(ticket_number: str, body: RejectBody, user: UserPrincipal = Depends(partner_only),
                 session: AsyncSession = Depends(get_session),
                 identity: IdentityClient = Depends(get_identity)) -> dict:
    return await commit_or_keep(session, A.decide(session, identity, user.user_id, ticket_number, A.REJECT,
                                                  body.reason))
