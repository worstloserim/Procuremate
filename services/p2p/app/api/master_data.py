"""Data admin APIs for master data (docs/P2P_DESIGN.md sections 2, 3, 8). Batch P1.3a.

Roles (deny by default, ff_auth require_role):
  projects, tasks, budgets, items   data_admin
  vendors, vendor-item mappings     data_admin, procurement (section 2: procurement adds vendors and mappings)
Through the gateway the path is /api/p2p/master/... (Vite and Nginx remove /api/p2p).
Each write commits once: the change and its outbox audit event together (rule 10).
"""
from decimal import Decimal

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import PlainTextResponse
from ff_auth import AuthError, UserPrincipal
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.core.auth import auth
from app.db import get_session
from app.masterdata import csv_import
from app.masterdata import service as S

router = APIRouter(prefix="/master", tags=["master data"])
data_admin = auth.require_role("data_admin")
vendor_editor = auth.require_role("data_admin", "procurement")


def get_identity() -> IdentityClient:
    """One place to swap Identity in tests (app.dependency_overrides)."""
    return IdentityClient()


class Body(BaseModel):
    """Field checks happen in app/masterdata/fields.py (same messages as the CSV import);
    here we only refuse unknown fields."""
    model_config = ConfigDict(extra="forbid")


class ProjectCreate(Body):
    project_code: str
    name: str
    partner_user_id: str
    status: str | None = None
    budget: Decimal | str | None = None


class ProjectUpdate(Body):
    name: str | None = None
    partner_user_id: str | None = None
    status: str | None = None


class BudgetUpdate(Body):
    amount: Decimal | str


class TaskCreate(Body):
    task_code: str
    name: str
    status: str | None = None


class TaskUpdate(Body):
    name: str | None = None
    status: str | None = None


class ItemFields(Body):
    name: str | None = None
    description: str | None = None
    unit: str | None = None
    category: str | None = None
    item_type: str | None = None
    status: str | None = None


class ItemCreate(ItemFields):
    item_code: str


class VendorFields(Body):
    name: str | None = None
    contact_person: str | None = None
    quote_email: str | None = None
    accounts_email: str | None = None
    phone: str | None = None
    gstin: str | None = None
    pan: str | None = None
    address: str | None = None
    payment_terms_days: int | str | None = None
    status: str | None = None


class VendorCreate(VendorFields):
    vendor_code: str | None = None     # blank -> next V####
    confirm_new: bool = False          # "Create anyway" after a 409 possible_duplicate


class VendorItemFields(Body):
    latest_price: Decimal | str | None = None
    lead_time_days: int | str | None = None
    warranty: str | None = None
    status: str | None = None


class VendorItemCreate(VendorItemFields):
    vendor_code: str
    item_code: str


def _given(body: BaseModel) -> dict:
    """PUT: only the fields that were sent. null clears an optional field."""
    return body.model_dump(exclude_unset=True)


# ---------------------------------------------------------------- partners (for the owner dropdown)
@router.get("/partners")
async def partners(user: UserPrincipal = Depends(data_admin),
                   identity: IdentityClient = Depends(get_identity)) -> dict:
    return {"partners": await identity.partners()}


# ---------------------------------------------------------------- projects and budgets
@router.get("/projects")
async def list_projects(user: UserPrincipal = Depends(data_admin),
                        session: AsyncSession = Depends(get_session)) -> dict:
    return {"projects": await S.list_projects(session)}


@router.post("/projects", status_code=201)
async def create_project(body: ProjectCreate, user: UserPrincipal = Depends(data_admin),
                         session: AsyncSession = Depends(get_session),
                         identity: IdentityClient = Depends(get_identity)) -> dict:
    project, action = await S.create_project(session, identity, user.user_id, body.model_dump())
    await session.commit()
    return {"action": action, "project": S.project_view(project, await S.get_budget(session, project.id))}


@router.put("/projects/{code}")
async def update_project(code: str, body: ProjectUpdate, user: UserPrincipal = Depends(data_admin),
                         session: AsyncSession = Depends(get_session),
                         identity: IdentityClient = Depends(get_identity)) -> dict:
    project, action = await S.update_project(session, identity, user.user_id, code, _given(body))
    await session.commit()
    return {"action": action, "project": S.project_view(project, await S.get_budget(session, project.id))}


@router.put("/projects/{code}/budget")
async def update_budget(code: str, body: BudgetUpdate, user: UserPrincipal = Depends(data_admin),
                        session: AsyncSession = Depends(get_session)) -> dict:
    project, budget, action = await S.update_budget(session, user.user_id, code, body.model_dump())
    await session.commit()
    return {"action": action, "project_code": project.project_code, "budget": S.budget_view(budget)}


# ---------------------------------------------------------------- tasks
@router.get("/projects/{code}/tasks")
async def list_tasks(code: str, user: UserPrincipal = Depends(data_admin),
                     session: AsyncSession = Depends(get_session)) -> dict:
    return {"tasks": await S.list_tasks(session, code)}


@router.post("/projects/{code}/tasks", status_code=201)
async def create_task(code: str, body: TaskCreate, user: UserPrincipal = Depends(data_admin),
                      session: AsyncSession = Depends(get_session)) -> dict:
    project, task, action = await S.create_task(session, user.user_id, code, body.model_dump())
    await session.commit()
    return {"action": action, "task": S.task_view(task, project)}


@router.put("/projects/{code}/tasks/{task_code}")
async def update_task(code: str, task_code: str, body: TaskUpdate, user: UserPrincipal = Depends(data_admin),
                      session: AsyncSession = Depends(get_session)) -> dict:
    project, task, action = await S.update_task(session, user.user_id, code, task_code, _given(body))
    await session.commit()
    return {"action": action, "task": S.task_view(task, project)}


# ---------------------------------------------------------------- items
@router.get("/items")
async def list_items(user: UserPrincipal = Depends(vendor_editor),
                     session: AsyncSession = Depends(get_session)) -> dict:
    # procurement may read items (to map vendors to them) but not change them
    return {"items": await S.list_items(session)}


@router.post("/items", status_code=201)
async def create_item(body: ItemCreate, user: UserPrincipal = Depends(data_admin),
                      session: AsyncSession = Depends(get_session)) -> dict:
    item, action = await S.create_item(session, user.user_id, body.model_dump())
    await session.commit()
    return {"action": action, "item": S.item_view(item)}


@router.put("/items/{code}")
async def update_item(code: str, body: ItemFields, user: UserPrincipal = Depends(data_admin),
                      session: AsyncSession = Depends(get_session)) -> dict:
    item, action = await S.update_item(session, user.user_id, code, _given(body))
    await session.commit()
    return {"action": action, "item": S.item_view(item)}


# ---------------------------------------------------------------- vendors
@router.get("/vendors")
async def list_vendors(user: UserPrincipal = Depends(vendor_editor),
                       session: AsyncSession = Depends(get_session)) -> dict:
    return {"vendors": await S.list_vendors(session)}


@router.post("/vendors", status_code=201)
async def create_vendor(body: VendorCreate, user: UserPrincipal = Depends(vendor_editor),
                        session: AsyncSession = Depends(get_session)) -> dict:
    vendor, action = await S.create_vendor(session, user.user_id, body.model_dump(exclude={"confirm_new"}),
                                           confirm_new=body.confirm_new)
    await session.commit()
    return {"action": action, "vendor": S.vendor_view(vendor)}


@router.put("/vendors/{code}")
async def update_vendor(code: str, body: VendorFields, user: UserPrincipal = Depends(vendor_editor),
                        session: AsyncSession = Depends(get_session)) -> dict:
    vendor, action = await S.update_vendor(session, user.user_id, code, _given(body))
    await session.commit()
    return {"action": action, "vendor": S.vendor_view(vendor)}


# ---------------------------------------------------------------- vendor-item mapping
@router.get("/vendor-items")
async def list_vendor_items(user: UserPrincipal = Depends(vendor_editor),
                            session: AsyncSession = Depends(get_session)) -> dict:
    return {"vendor_items": await S.list_vendor_items(session)}


@router.post("/vendor-items", status_code=201)
async def create_vendor_item(body: VendorItemCreate, user: UserPrincipal = Depends(vendor_editor),
                             session: AsyncSession = Depends(get_session)) -> dict:
    mapping, vendor, item, action = await S.create_vendor_item(session, user.user_id, body.model_dump())
    await session.commit()
    return {"action": action, "vendor_item": S.vendor_item_view(mapping, vendor, item)}


@router.put("/vendor-items/{vendor_code}/{item_code}")
async def update_vendor_item(vendor_code: str, item_code: str, body: VendorItemFields,
                             user: UserPrincipal = Depends(vendor_editor),
                             session: AsyncSession = Depends(get_session)) -> dict:
    mapping, vendor, item, action = await S.update_vendor_item(session, user.user_id, vendor_code, item_code,
                                                               _given(body))
    await session.commit()
    return {"action": action, "vendor_item": S.vendor_item_view(mapping, vendor, item)}


# ---------------------------------------------------------------- CSV import
def _may_import(user: UserPrincipal, entity: str) -> None:
    if entity not in csv_import.COLUMNS:
        raise S.MasterDataError(404, "unknown_entity",
                                f"Import works for: {', '.join(csv_import.COLUMNS)}.")
    if not user.has_any_role(*csv_import.EDITORS[entity]):
        raise AuthError(403, "forbidden", "You do not have access to this.")


@router.get("/import/{entity}/template", response_class=PlainTextResponse)
async def import_template(entity: str, user: UserPrincipal = Depends(auth.current_user)) -> PlainTextResponse:
    _may_import(user, entity)
    return PlainTextResponse(csv_import.template(entity), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{entity}_template.csv"'})


@router.post("/import/{entity}")
async def import_file(entity: str, file: UploadFile = File(...),
                      user: UserPrincipal = Depends(auth.current_user),
                      session: AsyncSession = Depends(get_session),
                      identity: IdentityClient = Depends(get_identity)) -> dict:
    _may_import(user, entity)
    # read one byte more than allowed, so a too-big file is noticed without reading all of it
    data = await file.read(csv_import.get_settings().csv_max_bytes + 1)
    result = await csv_import.import_csv(session, identity, user.user_id, entity, file.filename, data)
    await session.commit()
    return result
