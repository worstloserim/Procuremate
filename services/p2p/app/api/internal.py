"""APIs for the Chat service's Request agent (docs/P2P_DESIGN.md sections 4, 10, 11; Batch P1.4).

Only the Chat service calls these: it sends the shared INTERNAL_SERVICE_KEY (X-Service-Key) AND the employee's
own token (same rule as Human Support's POST /handoffs). The requester is always the user in the verified
token, never a value from the body. The gateway never routes /internal (docker/nginx/default.conf).

  GET  /internal/items/search?q=               catalogue match (active items only)
  POST /internal/requests/estimate             stage 1 (201 new, 200 same request_id again)
  POST /internal/requests/sourcing             stage 1 for an item NOT in the catalogue (P1.7, no estimate)
  POST /internal/requests/{id}/codes           stages 2 and 3
  PATCH /internal/requests/{id}/delivery       stage 1 later: new delivery address until the ticket is raised
  POST /internal/requests/{id}/confirm         stage 4 (201 raised, 200 already raised)
"""
import hmac
import re
import uuid
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from ff_auth import UserPrincipal
from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.master_data import get_identity
from app.clients.identity import IdentityClient
from app.core.auth import auth
from app.db import get_session
from app.models import Item, Vendor, VendorItem
from app.settings import get_settings
from app.supervisor import purchase as P
from app.supervisor import sourcing as SOURCING
from app.tools.errors import commit_or_keep


def chat_service_only(x_service_key: str | None = Header(default=None)) -> None:
    expected = get_settings().internal_service_key.get_secret_value()
    if not x_service_key or not hmac.compare_digest(x_service_key, expected):
        raise HTTPException(403, "Only the Chat service can call this.")


router = APIRouter(prefix="/internal", tags=["chat (internal)"], dependencies=[Depends(chat_service_only)])
SEARCH_LIMIT = 10


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EstimateBody(Body):
    request_id: str
    item_code: str
    quantity: Decimal | str
    need_by: date | str
    delivery_location: str | None = None


class SourcingBody(Body):
    request_id: str
    item_name: str
    specification: str | None = None
    quantity: Decimal | str
    need_by: date | str
    delivery_location: str | None = None


class CodesBody(Body):
    project_code: str
    task_code: str


def _like(q: str) -> str:
    escaped = q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def word_forms(word: str) -> set[str]:
    """A word and its simple singular: "laptops" -> laptop, "boxes" -> box/boxe, "repairs" -> repair."""
    forms = {word}
    if len(word) > 3 and word.endswith("es"):
        forms.add(word[:-2])
    if len(word) > 2 and word.endswith("s"):
        forms.add(word[:-1])
    return forms


def query_words(q: str) -> list[str]:
    """Words of the search, lower case; one-letter words ("a", "2") are ignored unless nothing else is left."""
    words = [w.lower() for w in re.split(r"\s+", q.strip()) if w]
    longer = [w for w in words if len(w) >= 2]
    return longer or words


@router.get("/items/search")
async def search_items(q: str = Query(min_length=2, max_length=100),
                       user: UserPrincipal = Depends(auth.current_user),
                       session: AsyncSession = Depends(get_session)) -> dict:
    """The Request agent turns the requester's words into a search; the item must exist (section 9).
    Lead time answers "how long will it take" (section 3).
    Word match (P1.5 fix): every word of q, or its simple singular form, must appear in the item code, name or
    description, so "laptops" finds "Laptop" and "dell laptops" finds "Laptop Dell 5440"."""
    fields = (Item.item_code, Item.name, Item.description)
    per_word = [or_(*[f.ilike(_like(form), escape="\\") for form in word_forms(word) for f in fields])
                for word in query_words(q)]
    vendors = (select(VendorItem.item_id, func.count().label("vendors"),
                      func.min(VendorItem.lead_time_days).label("lead_min"),
                      func.max(VendorItem.lead_time_days).label("lead_max"))
               .join(Vendor, Vendor.id == VendorItem.vendor_id)
               .where(VendorItem.status == "active", Vendor.status == "active")
               .group_by(VendorItem.item_id).subquery())
    rows = await session.execute(
        select(Item, vendors.c.vendors, vendors.c.lead_min, vendors.c.lead_max)
        .outerjoin(vendors, vendors.c.item_id == Item.id)
        .where(Item.status == "active", and_(*per_word))
        .order_by(Item.name, Item.item_code).limit(SEARCH_LIMIT))
    return {"items": [{"item_code": i.item_code, "name": i.name, "description": i.description, "unit": i.unit,
                       "category": i.category, "item_type": i.item_type, "active_vendors": n or 0,
                       "lead_time_days": None if lead_max is None else {"min": lead_min, "max": lead_max}}
                      for i, n, lead_min, lead_max in rows.all()]}


@router.post("/requests/estimate", status_code=201)
async def estimate(body: EstimateBody, response: Response, user: UserPrincipal = Depends(auth.current_user),
                   session: AsyncSession = Depends(get_session),
                   identity: IdentityClient = Depends(get_identity)) -> dict:
    answer, created = await commit_or_keep(session, P.start_request(session, identity, user.user_id,
                                                                     body.model_dump()))
    if not created:
        response.status_code = 200
    return answer


@router.post("/requests/sourcing", status_code=201)
async def sourcing(body: SourcingBody, response: Response, user: UserPrincipal = Depends(auth.current_user),
                   session: AsyncSession = Depends(get_session),
                   identity: IdentityClient = Depends(get_identity)) -> dict:
    """P1.7: an item that is not in the catalogue. No estimate; codes and confirm use the routes below."""
    answer, created = await commit_or_keep(session, SOURCING.start_sourcing(session, identity, user.user_id,
                                                                             body.model_dump()))
    if not created:
        response.status_code = 200
    return answer


@router.post("/requests/{requisition_id}/codes")
async def codes(requisition_id: uuid.UUID, body: CodesBody, user: UserPrincipal = Depends(auth.current_user),
                session: AsyncSession = Depends(get_session),
                identity: IdentityClient = Depends(get_identity)) -> dict:
    return await commit_or_keep(session, P.check_request_codes(session, identity, user.user_id, requisition_id,
                                                               body.model_dump()))


class DeliveryBody(Body):
    delivery_location: str


@router.patch("/requests/{requisition_id}/delivery")
async def change_delivery(requisition_id: uuid.UUID, body: DeliveryBody,
                          user: UserPrincipal = Depends(auth.current_user),
                          session: AsyncSession = Depends(get_session),
                          identity: IdentityClient = Depends(get_identity)) -> dict:
    """Stage 1, changed later: a new delivery address until the RT ticket is raised (P1.5)."""
    return await commit_or_keep(session, P.change_delivery(session, identity, user.user_id, requisition_id,
                                                           body.model_dump()))


@router.post("/requests/{requisition_id}/confirm", status_code=201)
async def confirm(requisition_id: uuid.UUID, response: Response, user: UserPrincipal = Depends(auth.current_user),
                  session: AsyncSession = Depends(get_session),
                  identity: IdentityClient = Depends(get_identity)) -> dict:
    answer = await commit_or_keep(session, P.confirm(session, identity, user.user_id, requisition_id))
    if not answer["created"]:
        response.status_code = 200
    return answer
