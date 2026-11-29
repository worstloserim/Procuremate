"""Service-to-service APIs. Never through the gateway (Nginx returns 404 for /internal).

P2P and its timer worker read the hierarchy, partners and finance agents here (P2P_DESIGN section 3: stored only in Identity,
P2P reads it through the Identity API). The worker has no user token, so the shared
INTERNAL_SERVICE_KEY is the proof (same pattern as Human Support's POST /handoffs).
"""
import hmac
import uuid

from fastapi import APIRouter, Depends, Header
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.services import admin_service, hierarchy_service
from app.services.admin_service import AdminError
from app.settings import get_settings

router = APIRouter(prefix="/internal", tags=["internal"])


def services_only(x_service_key: str | None = Header(default=None)) -> None:
    expected = get_settings().internal_service_key.get_secret_value()
    if not x_service_key or not hmac.compare_digest(x_service_key, expected):
        raise AdminError(403, "forbidden", "Only ProcureMate services can call this.")


@router.get("/partners", dependencies=[Depends(services_only)])
async def partners(session: AsyncSession = Depends(get_session)) -> dict:
    """Active users with an active 'partner' role (not revoked, not expired), for P2P's project owner
    dropdown and CSV partner_email lookup (P1.3a). Only id, name and email."""
    rows = await hierarchy_service.active_partners(session)
    return {"partners": [{"id": str(u.id), "full_name": u.full_name, "email": u.email} for u in rows]}


@router.get("/finance-agents", dependencies=[Depends(services_only)])
async def finance_agents(session: AsyncSession = Depends(get_session)) -> dict:
    """Active users with an active 'finance_support_agent' role, for P2P's finance agents dropdown
    (P1.3c, P2P_DESIGN section 3). Only id, name and email."""
    rows = await hierarchy_service.active_users_with_role(session, "finance_support_agent")
    return {"finance_agents": [{"id": str(u.id), "full_name": u.full_name, "email": u.email} for u in rows]}


@router.get("/procurement-users", dependencies=[Depends(services_only)])
async def procurement_users(session: AsyncSession = Depends(get_session)) -> dict:
    """Active users with an active 'procurement' role (P1.7): P2P emails them sourcing reminders and
    cancellations. Only id, name and email."""
    rows = await hierarchy_service.active_users_with_role(session, "procurement")
    return {"procurement_users": [{"id": str(u.id), "full_name": u.full_name, "email": u.email} for u in rows]}


@router.get("/users/{user_id}/hierarchy", dependencies=[Depends(services_only)])
async def user_hierarchy(user_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> dict:
    user = await admin_service.get_user(session, user_id)
    return {
        "user_id": str(user.id), "full_name": user.full_name, "email": user.email,
        "is_active": user.is_active,
        **await hierarchy_service.hierarchy_view(session, user),
        # P1.3c: P2P checks this before saving a finance agent (fail closed). Only here, not in /users/me.
        "is_finance_agent": await hierarchy_service.has_active_role(session, user.id, "finance_support_agent"),
    }
