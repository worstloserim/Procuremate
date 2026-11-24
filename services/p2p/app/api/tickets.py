"""Ticket APIs for finance agents and procurement (docs/P2P_DESIGN.md sections 2, 5, 8, 12; Batch P1.4).

Roles (deny by default):
  finance_support_agent   every P2P ticket: list, detail, work and customer notes, reassign (+ GET /tickets/agents)
  procurement             procurement (PT) tickets only: list, detail, work notes
Through the gateway the path is /api/p2p/tickets/... A ticket the caller may not see answers 404.
"""
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query
from ff_auth import AuthError, UserPrincipal
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.master_data import get_identity
from app.clients.identity import IdentityClient
from app.core.auth import auth
from app.db import get_session
from app.models import FinanceAgent, Ticket
from app.tickets import views as V
from app.tools import ticket as T
from app.tools.errors import PurchaseError, commit_or_keep

router = APIRouter(prefix="/tickets", tags=["tickets"])
AGENT = "finance_support_agent"
reader = auth.require_role(AGENT, "procurement")
agent_only = auth.require_role(AGENT)


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoteBody(Body):
    note_type: Literal["work", "customer"]
    body: str = Field(min_length=1, max_length=4000)


class ReassignBody(Body):
    agent_user_id: uuid.UUID
    reason: str = Field(min_length=1, max_length=500)


def _is_agent(user: UserPrincipal) -> bool:
    return user.has_any_role(AGENT)


async def _visible(session: AsyncSession, user: UserPrincipal, number: str, *, lock: bool = False) -> Ticket:
    ticket = await V.get_ticket(session, number, lock=lock)
    if not _is_agent(user) and ticket.ticket_type != "procurement":
        raise PurchaseError(404, "ticket_not_found", f"Ticket {number} does not exist.")
    return ticket


@router.get("")
async def list_tickets(ticket_type: Literal["rt", "procurement"] | None = Query(default=None, alias="type"),
                       status: Literal[T.STATUSES] | None = None,   # type: ignore[valid-type]
                       mine: bool = False, include_closed: bool = False,
                       user: UserPrincipal = Depends(reader),
                       session: AsyncSession = Depends(get_session)) -> dict:
    if not _is_agent(user):
        ticket_type = "procurement"   # procurement sees only its own tickets
    tickets = await V.list_tickets(session, ticket_type=ticket_type, status=status,
                                   agent_id=user.user_id if mine else None, include_closed=include_closed)
    return {"tickets": tickets}


@router.get("/agents")
async def reassign_choices(user: UserPrincipal = Depends(agent_only),
                           session: AsyncSession = Depends(get_session),
                           identity: IdentityClient = Depends(get_identity)) -> dict:
    """Who a ticket can be reassigned to (Batch P1.5): active finance agents with the P2P skill whose
    finance_support_agent role Identity still confirms. Identity down -> 503 (fail closed): a list we cannot
    check is not offered. The reassign itself is checked again in T.reassign. Read only: no outbox event."""
    people = {p["id"]: p for p in await identity.finance_agents()}   # IdentityUnavailable -> 503
    agents = (await session.scalars(select(FinanceAgent).where(FinanceAgent.status == "active",
                                                               FinanceAgent.p2p_skill.is_(True))
                                    .order_by(FinanceAgent.created_at))).all()
    return {"agents": [{"user_id": str(a.user_id), "full_name": people[str(a.user_id)]["full_name"],
                        "email": people[str(a.user_id)]["email"]}
                       for a in agents if str(a.user_id) in people]}


@router.get("/{number}")
async def ticket_detail(number: str, user: UserPrincipal = Depends(reader),
                        session: AsyncSession = Depends(get_session)) -> dict:
    return await V.ticket_detail(session, await _visible(session, user, number))


async def _add_note(session, user: UserPrincipal, number: str, body: NoteBody) -> dict:
    ticket = await _visible(session, user, number, lock=True)
    if body.note_type == "customer" and not _is_agent(user):
        raise AuthError(403, "forbidden", "Only finance agents add customer notes.")
    note = await T.add_note(session, ticket, body.note_type, body.body.strip(), author_id=str(user.user_id),
                            author_type="person")
    return {"ticket_number": ticket.ticket_number, "note": V.note_view(note)}


@router.post("/{number}/notes", status_code=201)
async def add_note(number: str, body: NoteBody, user: UserPrincipal = Depends(reader),
                   session: AsyncSession = Depends(get_session)) -> dict:
    return await commit_or_keep(session, _add_note(session, user, number, body))


async def _reassign(session, identity, user: UserPrincipal, number: str, body: ReassignBody) -> dict:
    ticket = await _visible(session, user, number, lock=True)
    changed = await T.reassign(session, identity, ticket, body.agent_user_id, actor=user.user_id,
                               reason=body.reason.strip())
    return {"action": "reassigned" if changed else "unchanged", "ticket_number": ticket.ticket_number,
            "assigned_agent_id": str(ticket.assigned_agent_id) if ticket.assigned_agent_id else None}


@router.post("/{number}/reassign")
async def reassign(number: str, body: ReassignBody, user: UserPrincipal = Depends(agent_only),
                   session: AsyncSession = Depends(get_session),
                   identity: IdentityClient = Depends(get_identity)) -> dict:
    return await commit_or_keep(session, _reassign(session, identity, user, number, body))
