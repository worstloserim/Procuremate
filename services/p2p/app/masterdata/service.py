"""Create and update master data (docs/P2P_DESIGN.md section 3) with its audit event (section 13).

Every change writes p2p.master_data_changed to the outbox in the SAME transaction (rule 10). Nothing here
commits: the API route or the CSV import commits once, so the change and its event are saved together.
Nothing is deleted (rule 11): projects and tasks are closed, items, vendors, mappings and vendor penalty
terms made inactive, finance agents marked away.
Company details and the mailbox are in app/masterdata/settings_data.py.

Three kinds of functions per entity:
  create_*  API POST: check fields, 409 if the code exists with other values (same values: return it, rule 12)
  update_*  API PUT: check only the given fields
  upsert_*  CSV import: values already checked; create or update by code
"""
import logging
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient, IdentityUnavailable
from app.events.publisher import publish
from app.masterdata import fields as F
from app.models import Budget, FinanceAgent, Item, PenaltyTerms, Project, Task, Vendor, VendorItem

log = logging.getLogger("p2p.masterdata")

PROJECT_FIELDS = ("project_code", "name", "partner_user_id", "status")
TASK_FIELDS = ("task_code", "name", "status")
BUDGET_FIELDS = ("amount", "spent", "committed")
ITEM_FIELDS = tuple(F.ITEM)
VENDOR_FIELDS = tuple(F.VENDOR)
VENDOR_ITEM_FIELDS = tuple(F.VENDOR_ITEM)
PENALTY_FIELDS = tuple(F.PENALTY)
AGENT_FIELDS = tuple(F.FINANCE_AGENT)
MASKED = {"pan", "gstin", "phone"}   # last 4 characters only in audit events (section 13)
ZERO = Decimal("0.00")


class MasterDataError(Exception):
    def __init__(self, status: int, code: str, message: str, field: str | None = None,
                 details: dict | None = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.field, self.details = status, code, message, field, details


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _plain(value):
    if isinstance(value, (Decimal, uuid.UUID)):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def snapshot(obj, names) -> dict:
    return {n: _plain(getattr(obj, n)) for n in names}


def _masked(values: dict | None) -> dict | None:
    if values is None:
        return None
    return {k: (F.mask_id(v) if k in MASKED else v) for k, v in values.items()}


def _same(obj, values: dict) -> bool:
    return all(_plain(getattr(obj, k)) == _plain(v) for k, v in values.items())


async def _save(session: AsyncSession, actor: uuid.UUID, entity: str, code: str, obj, values: dict,
                names, *, is_new: bool, extra: dict | None = None) -> str:
    """Apply values, write ONE audit event with old/new values. Returns created | updated | unchanged.
    An update that changes nothing writes no event. extra: more fields for the event (codes only)."""
    old = None if is_new else snapshot(obj, names)
    for key, value in values.items():
        setattr(obj, key, value)
    new = snapshot(obj, names)
    if old == new:
        return "unchanged"
    obj.updated_by = actor
    if is_new:
        session.add(obj)
    else:
        obj.updated_at = _now()
    await session.flush()

    action = "created" if is_new else "updated"
    if not is_new:   # only the fields that changed
        changed = [n for n in names if old[n] != new[n]]
        old, new = {n: old[n] for n in changed}, {n: new[n] for n in changed}
    publish(session, "p2p.master_data_changed", entity=entity, code=code, action=action,
            old=_masked(old), new=_masked(new), changed_by=str(actor), **(extra or {}))
    log.info("master_data_changed", extra={"entity": entity, "code": code, "action": action,
                                            "fields": len(new)})
    return action


def _conflict(what: str, code: str) -> MasterDataError:
    return MasterDataError(409, "already_exists", f"{what} {code} already exists with other values. "
                                                  "Edit it instead.")


def _invalid(error: F.Invalid) -> MasterDataError:
    return MasterDataError(422, "invalid_fields", "Some fields are not valid.", field=error.errors[0].field,
                           details={"errors": [{"field": e.field, "message": e.message} for e in error.errors]})


def _clean(spec, raw, *, partial=False) -> dict:
    try:
        return F.clean(spec, raw, partial=partial)
    except F.Invalid as error:
        raise _invalid(error) from None


# ---------------------------------------------------------------- lookups
async def find_project(session: AsyncSession, code: str) -> Project | None:
    return await session.scalar(select(Project).where(Project.project_code == code.strip().upper()))


async def get_project(session: AsyncSession, code: str) -> Project:
    project = await find_project(session, code)
    if project is None:
        raise MasterDataError(404, "project_not_found", f"Project {code} does not exist.")
    return project


async def find_task(session: AsyncSession, project_id: uuid.UUID, task_code: str) -> Task | None:
    return await session.scalar(select(Task).where(Task.project_id == project_id,
                                                   Task.task_code == task_code.strip().upper()))


async def find_item(session: AsyncSession, code: str) -> Item | None:
    return await session.scalar(select(Item).where(Item.item_code == code.strip().upper()))


async def get_item(session: AsyncSession, code: str) -> Item:
    item = await find_item(session, code)
    if item is None:
        raise MasterDataError(404, "item_not_found", f"Item {code} does not exist.")
    return item


async def find_vendor(session: AsyncSession, code: str) -> Vendor | None:
    return await session.scalar(select(Vendor).where(Vendor.vendor_code == code.strip().upper()))


async def get_vendor(session: AsyncSession, code: str) -> Vendor:
    vendor = await find_vendor(session, code)
    if vendor is None:
        raise MasterDataError(404, "vendor_not_found", f"Vendor {code} does not exist.")
    return vendor


async def vendor_by_gstin(session: AsyncSession, gstin: str) -> Vendor | None:
    return await session.scalar(select(Vendor).where(Vendor.gstin == gstin))


async def vendor_by_name(session: AsyncSession, name: str) -> Vendor | None:
    """A9: trimmed, repeated spaces collapsed, case-insensitive."""
    normal = func.lower(func.regexp_replace(func.btrim(Vendor.name), r"\s+", " ", "g"))
    return await session.scalar(select(Vendor).where(normal == F.normal_name(name)).limit(1))


async def find_vendor_item(session: AsyncSession, vendor_id, item_id) -> VendorItem | None:
    return await session.get(VendorItem, (vendor_id, item_id))


# ---------------------------------------------------------------- partner check (fail closed)
async def check_owner(identity: IdentityClient, user_id: uuid.UUID) -> None:
    """The owner must be an active user holding the partner role (section 2: the partner owns projects).
    IdentityUnavailable is NOT caught: the route answers 503 and nothing is saved."""
    person = await identity.hierarchy(user_id)
    if person is None or not person.get("is_active") or not person.get("is_partner"):
        raise MasterDataError(422, "owner_not_partner",
                              "The project owner must be an active user with the partner role.",
                              field="partner_user_id")


# ---------------------------------------------------------------- projects and budgets
async def create_project(session, identity, actor, raw: dict) -> tuple[Project, str]:
    values = _clean({**F.PROJECT, "partner_user_id": F.Field(F.user_id, required=True),
                     "budget": F.Field(F.money)}, raw)
    budget = values.pop("budget")
    existing = await find_project(session, values["project_code"])
    if existing is not None:
        current = await get_budget(session, existing.id)
        if _same(existing, values) and (budget is None or (current and current.amount == budget)):
            return existing, "unchanged"
        raise _conflict("Project", values["project_code"])
    await check_owner(identity, values["partner_user_id"])
    return await _insert_project(session, actor, values, budget)


async def update_project(session, identity, actor, code: str, raw: dict) -> tuple[Project, str]:
    project = await get_project(session, code)
    values = _clean({k: v for k, v in F.PROJECT.items() if k != "project_code"}
                    | {"partner_user_id": F.Field(F.user_id, required=True)}, raw, partial=True)
    if "partner_user_id" in values and values["partner_user_id"] != project.partner_user_id:
        await check_owner(identity, values["partner_user_id"])   # A8: a new owner must pass the check too
    action = await _save(session, actor, "project", project.project_code, project, values, PROJECT_FIELDS,
                         is_new=False)
    return project, action


async def upsert_project(session, actor, values: dict, budget: Decimal | None) -> str:
    """CSV row; the owner was already checked once per partner."""
    project = await find_project(session, values["project_code"])
    if project is None:
        return (await _insert_project(session, actor, values, budget))[1]
    action = await _save(session, actor, "project", project.project_code, project, values, PROJECT_FIELDS,
                         is_new=False)
    if budget is not None:
        _, budget_action = await set_budget(session, actor, project, budget)
        if budget_action != "unchanged":
            action = "updated"
    return action


async def _insert_project(session, actor, values: dict, budget: Decimal | None) -> tuple[Project, str]:
    project = Project(**values)
    action = await _save(session, actor, "project", project.project_code, project, {}, PROJECT_FIELDS,
                         is_new=True)
    await set_budget(session, actor, project, budget if budget is not None else ZERO)
    return project, action


async def get_budget(session: AsyncSession, project_id: uuid.UUID, *, lock: bool = False) -> Budget | None:
    query = select(Budget).where(Budget.project_id == project_id)
    if lock:
        # Row lock until commit: a PO or payment (later batches) cannot change spent / committed between
        # our check and our save. populate_existing reloads the row we already hold in the session.
        query = query.with_for_update().execution_options(populate_existing=True)
    return await session.scalar(query)


def below_used(budget: Budget | None, amount: Decimal) -> MasterDataError | None:
    if budget is None:
        return None
    used = budget.spent + budget.committed
    if amount >= used:
        return None
    return MasterDataError(
        422, "budget_below_used",
        f"The budget cannot be less than spent + committed ({used}).", field="amount",
        details={"spent": str(budget.spent), "committed": str(budget.committed), "minimum": str(used)})


async def set_budget(session, actor, project: Project, amount: Decimal) -> tuple[Budget, str]:
    """amount may not go below spent + committed (owner decision, 24 Nov). The row is locked first."""
    budget = await get_budget(session, project.id, lock=True)
    is_new = budget is None
    if is_new:
        budget = Budget(project_id=project.id, amount=ZERO, spent=ZERO, committed=ZERO)
    error = below_used(budget, amount)
    if error:
        raise error
    action = await _save(session, actor, "budget", project.project_code, budget, {"amount": amount},
                         BUDGET_FIELDS, is_new=is_new)
    return budget, action


async def update_budget(session, actor, code: str, raw: dict) -> tuple[Project, Budget, str]:
    project = await get_project(session, code)
    amount = _clean({"amount": F.Field(F.money, required=True)}, raw)["amount"]
    budget, action = await set_budget(session, actor, project, amount)
    return project, budget, action


# ---------------------------------------------------------------- tasks
async def create_task(session, actor, project_code: str, raw: dict) -> tuple[Project, Task, str]:
    project = await get_project(session, project_code)
    values = _clean(F.TASK, raw)
    existing = await find_task(session, project.id, values["task_code"])
    if existing is not None:
        if _same(existing, values):
            return project, existing, "unchanged"
        raise _conflict("Task", f"{project.project_code}/{values['task_code']}")
    task, action = await _insert_task(session, actor, project, values)
    return project, task, action


async def update_task(session, actor, project_code: str, task_code: str, raw: dict) -> tuple[Project, Task, str]:
    project = await get_project(session, project_code)
    task = await find_task(session, project.id, task_code)
    if task is None:
        raise MasterDataError(404, "task_not_found", f"Task {task_code} does not exist under {project.project_code}.")
    values = _clean({k: v for k, v in F.TASK.items() if k != "task_code"}, raw, partial=True)
    action = await _save(session, actor, "task", f"{project.project_code}/{task.task_code}", task, values,
                         TASK_FIELDS, is_new=False)
    return project, task, action


async def upsert_task(session, actor, project: Project, values: dict) -> str:
    task = await find_task(session, project.id, values["task_code"])
    if task is None:
        return (await _insert_task(session, actor, project, values))[1]
    return await _save(session, actor, "task", f"{project.project_code}/{task.task_code}", task, values,
                       TASK_FIELDS, is_new=False)


async def _insert_task(session, actor, project: Project, values: dict) -> tuple[Task, str]:
    task = Task(project_id=project.id, **values)
    action = await _save(session, actor, "task", f"{project.project_code}/{task.task_code}", task, {},
                         TASK_FIELDS, is_new=True)
    return task, action


# ---------------------------------------------------------------- items
async def create_item(session, actor, raw: dict) -> tuple[Item, str]:
    values = _clean(F.ITEM, raw)
    existing = await find_item(session, values["item_code"])
    if existing is not None:
        if _same(existing, values):
            return existing, "unchanged"
        raise _conflict("Item", values["item_code"])
    return await upsert_item(session, actor, values)


async def update_item(session, actor, code: str, raw: dict) -> tuple[Item, str]:
    item = await get_item(session, code)
    values = _clean({k: v for k, v in F.ITEM.items() if k != "item_code"}, raw, partial=True)
    return item, await _save(session, actor, "item", item.item_code, item, values, ITEM_FIELDS, is_new=False)


async def upsert_item(session, actor, values: dict) -> tuple[Item, str]:
    item = await find_item(session, values["item_code"])
    if item is None:
        item = Item(**values)
        return item, await _save(session, actor, "item", item.item_code, item, {}, ITEM_FIELDS, is_new=True)
    return item, await _save(session, actor, "item", item.item_code, item, values, ITEM_FIELDS, is_new=False)


# ---------------------------------------------------------------- vendors
async def next_vendor_code(session: AsyncSession) -> str:
    """V0001, V0002 ... from vendor_code_seq. A sequence never gives the same number twice, so two saves at
    the same time cannot get the same code. A number someone already typed by hand is skipped.
    f"{n:04d}" never cuts digits: 10000 -> V10000."""
    while True:
        n = await session.scalar(text("SELECT nextval('vendor_code_seq')"))
        candidate = f"V{n:04d}"
        if await find_vendor(session, candidate) is None:
            return candidate


async def _gstin_free(session, gstin: str | None, vendor_id: uuid.UUID | None) -> None:
    if not gstin:
        return
    other = await vendor_by_gstin(session, gstin)
    if other is not None and other.id != vendor_id:
        raise MasterDataError(409, "gstin_taken", f"GSTIN is already used by vendor {other.vendor_code}.",
                              field="gstin")


async def create_vendor(session, actor, raw: dict, *, confirm_new: bool = False) -> tuple[Vendor, str]:
    """API POST. With no vendor_code and no GSTIN, the name is the only way to spot a duplicate: a name that
    matches an existing vendor (A9 normalisation, inactive vendors too) gives 409 possible_duplicate, until the
    user confirms with confirm_new (the form's "Create anyway"). Then the audit event names the existing code."""
    values = _clean(F.VENDOR, raw)
    if values["vendor_code"]:
        existing = await find_vendor(session, values["vendor_code"])
        if existing is not None:
            if _same(existing, values):
                return existing, "unchanged"
            raise _conflict("Vendor", values["vendor_code"])
    await _gstin_free(session, values["gstin"], None)
    if values["vendor_code"] or values["gstin"]:
        return await upsert_vendor(session, actor, values, None)

    other = await vendor_by_name(session, values["name"])
    if other is None:
        return await upsert_vendor(session, actor, values, None)
    if not confirm_new:
        raise MasterDataError(409, "possible_duplicate", f"Vendor {other.vendor_code} ({other.name}) already exists.",
                              field="name", details={"vendor_code": other.vendor_code, "name": other.name,
                                                     "status": other.status})
    vendor, action = await upsert_vendor(session, actor, values, None,
                                         extra={"confirmed_duplicate_of": other.vendor_code})
    log.info("vendor_duplicate_confirmed", extra={"code": vendor.vendor_code, "duplicate_of": other.vendor_code})
    return vendor, action


async def update_vendor(session, actor, code: str, raw: dict) -> tuple[Vendor, str]:
    vendor = await get_vendor(session, code)
    values = _clean({k: v for k, v in F.VENDOR.items() if k != "vendor_code"}, raw, partial=True)
    if "gstin" in values:
        await _gstin_free(session, values["gstin"], vendor.id)
    return vendor, await _save(session, actor, "vendor", vendor.vendor_code, vendor, values, VENDOR_FIELDS,
                               is_new=False)


async def upsert_vendor(session, actor, values: dict, vendor: Vendor | None, *,
                        extra: dict | None = None) -> tuple[Vendor, str]:
    """vendor=None creates (with the next V#### when vendor_code is blank)."""
    if vendor is None:
        values = {**values, "vendor_code": values["vendor_code"] or await next_vendor_code(session)}
        vendor = Vendor(**values)
        return vendor, await _save(session, actor, "vendor", vendor.vendor_code, vendor, {}, VENDOR_FIELDS,
                                   is_new=True, extra=extra)
    values = {**values, "vendor_code": vendor.vendor_code}
    return vendor, await _save(session, actor, "vendor", vendor.vendor_code, vendor, values, VENDOR_FIELDS,
                               is_new=False)


# ---------------------------------------------------------------- vendor-item mapping
async def create_vendor_item(session, actor, raw: dict) -> tuple[VendorItem, Vendor, Item, str]:
    vendor = await get_vendor(session, str(raw.get("vendor_code") or ""))
    item = await get_item(session, str(raw.get("item_code") or ""))
    values = _clean(F.VENDOR_ITEM, raw)
    existing = await find_vendor_item(session, vendor.id, item.id)
    if existing is not None:
        if _same(existing, values):
            return existing, vendor, item, "unchanged"
        raise _conflict("Mapping", f"{vendor.vendor_code}/{item.item_code}")
    mapping, action = await upsert_vendor_item(session, actor, vendor, item, values)
    return mapping, vendor, item, action


async def update_vendor_item(session, actor, vendor_code: str, item_code: str,
                             raw: dict) -> tuple[VendorItem, Vendor, Item, str]:
    vendor, item = await get_vendor(session, vendor_code), await get_item(session, item_code)
    mapping = await find_vendor_item(session, vendor.id, item.id)
    if mapping is None:
        raise MasterDataError(404, "mapping_not_found",
                              f"Vendor {vendor.vendor_code} is not mapped to item {item.item_code}.")
    values = _clean(F.VENDOR_ITEM, raw, partial=True)
    _, action = await upsert_vendor_item(session, actor, vendor, item, values)
    return mapping, vendor, item, action


async def upsert_vendor_item(session, actor, vendor: Vendor, item: Item, values: dict) -> tuple[VendorItem, str]:
    mapping = await find_vendor_item(session, vendor.id, item.id)
    code = f"{vendor.vendor_code}/{item.item_code}"
    if mapping is None:
        mapping = VendorItem(vendor_id=vendor.id, item_id=item.id, price_updated_at=_now(), **values)
        return mapping, await _save(session, actor, "vendor_item", code, mapping, {}, VENDOR_ITEM_FIELDS,
                                    is_new=True)
    if "latest_price" in values and values["latest_price"] != mapping.latest_price:
        values = {**values, "price_updated_at": _now()}   # the estimate uses the latest price (stage 1)
    return mapping, await _save(session, actor, "vendor_item", code, mapping, values, VENDOR_ITEM_FIELDS,
                                is_new=False)


# ---------------------------------------------------------------- penalty terms (P1.3c)
# One company default (vendor_id NULL) plus optional per-vendor overrides (owner decision, 24 Nov).
# Both percentages are % of the PO value. Printed on every PO (Phase 2).
DEFAULT_TERMS = "DEFAULT"   # the "code" of the default row in audit events and URLs


async def find_penalty_terms(session: AsyncSession, vendor_id: uuid.UUID | None) -> PenaltyTerms | None:
    where = PenaltyTerms.vendor_id.is_(None) if vendor_id is None else PenaltyTerms.vendor_id == vendor_id
    return await session.scalar(select(PenaltyTerms).where(where))


async def set_penalty_terms(session, actor, vendor_code: str | None, raw: dict) -> tuple[PenaltyTerms, Vendor | None, str]:
    """PUT: creates the row (all required fields) or updates the given fields. vendor_code None = the default."""
    vendor = await get_vendor(session, vendor_code) if vendor_code else None
    terms = await find_penalty_terms(session, vendor.id if vendor else None)
    is_new = terms is None
    values = _clean(F.PENALTY, raw, partial=not is_new)
    if vendor is None and values.get("status") == "inactive":
        raise MasterDataError(422, "invalid_fields", "Some fields are not valid.", field="status",
                              details={"errors": [{"field": "status",
                                                   "message": "the company default is always active"}]})
    per_day = values.get("penalty_pct_per_day", terms.penalty_pct_per_day if terms else None)
    maximum = values.get("max_penalty_pct", terms.max_penalty_pct if terms else None)
    if per_day > maximum:   # addition 1 (owner, 24 Nov)
        raise MasterDataError(
            422, "invalid_fields", "Some fields are not valid.", field="penalty_pct_per_day",
            details={"errors": [{"field": "penalty_pct_per_day",
                                 "message": f"must not be greater than the maximum penalty ({maximum}%)"}]})
    code = vendor.vendor_code if vendor else DEFAULT_TERMS
    if is_new:
        terms = PenaltyTerms(vendor_id=vendor.id if vendor else None, **values)
        return terms, vendor, await _save(session, actor, "penalty_terms", code, terms, {}, PENALTY_FIELDS,
                                          is_new=True)
    return terms, vendor, await _save(session, actor, "penalty_terms", code, terms, values, PENALTY_FIELDS,
                                      is_new=False)


async def terms_for_vendor(session: AsyncSession, vendor_id: uuid.UUID) -> PenaltyTerms | None:
    """The terms a PO to this vendor gets: its active override, else the company default (None = not set)."""
    own = await find_penalty_terms(session, vendor_id)
    if own is not None and own.status == "active":
        return own
    return await find_penalty_terms(session, None)


def penalty_view(terms: PenaltyTerms, vendor: Vendor | None) -> dict:
    return {"vendor_code": vendor.vendor_code if vendor else None, "vendor_name": vendor.name if vendor else None,
            **{n: _plain(getattr(terms, n)) for n in PENALTY_FIELDS}}


async def list_penalty_terms(session: AsyncSession) -> dict:
    default = await find_penalty_terms(session, None)
    rows = await session.execute(select(PenaltyTerms, Vendor).join(Vendor, Vendor.id == PenaltyTerms.vendor_id)
                                 .order_by(Vendor.vendor_code))
    return {"default": penalty_view(default, None) if default else None,
            "vendors": [penalty_view(t, v) for t, v in rows.all()]}


# ---------------------------------------------------------------- finance agents (P1.3c)
async def check_agent(identity: IdentityClient, user_id: uuid.UUID) -> None:
    """Must be an active user with the finance_support_agent role, checked in Identity (section 3).
    IdentityUnavailable is NOT caught: the route answers 503 and nothing is saved (fail closed)."""
    person = await identity.hierarchy(user_id)
    if person is None or not person.get("is_active") or not person.get("is_finance_agent"):
        raise MasterDataError(422, "not_finance_agent",
                              "This person must be an active user with the finance support agent role.",
                              field="user_id")


async def get_agent(session: AsyncSession, user_id: uuid.UUID) -> FinanceAgent:
    agent = await session.get(FinanceAgent, user_id)
    if agent is None:
        raise MasterDataError(404, "agent_not_found", "This person is not in the finance agents list.")
    return agent


async def create_agent(session, identity, actor, raw: dict) -> tuple[FinanceAgent, str]:
    user = _clean({"user_id": F.Field(F.user_id, required=True)}, raw)["user_id"]
    values = _clean(F.FINANCE_AGENT, raw)
    existing = await session.get(FinanceAgent, user)
    if existing is not None:
        if _same(existing, values):
            return existing, "unchanged"
        raise _conflict("Finance agent", str(user))
    await check_agent(identity, user)
    agent = FinanceAgent(user_id=user, **values)
    return agent, await _save(session, actor, "finance_agent", str(user), agent, {}, AGENT_FIELDS, is_new=True)


async def update_agent(session, identity, actor, user_id: str, raw: dict) -> tuple[FinanceAgent, str]:
    agent = await get_agent(session, _clean({"user_id": F.Field(F.user_id, required=True)},
                                            {"user_id": user_id})["user_id"])
    values = _clean(F.FINANCE_AGENT, raw, partial=True)
    if values.get("status") == "active" and agent.status != "active":
        await check_agent(identity, agent.user_id)   # back from away: the role must still be there
    return agent, await _save(session, actor, "finance_agent", str(agent.user_id), agent, values, AGENT_FIELDS,
                              is_new=False)


def agent_view(agent: FinanceAgent, person: dict | None) -> dict:
    """person: from Identity's finance agents list, or None (role gone, or Identity not reachable)."""
    return {"user_id": str(agent.user_id), "status": agent.status, "p2p_skill": agent.p2p_skill,
            "full_name": person["full_name"] if person else None, "email": person["email"] if person else None}


async def list_agents(session: AsyncSession, identity: IdentityClient) -> dict:
    """Names come from Identity. Reading does not need to fail closed: when Identity is down the list still
    shows (names empty, identity_available false); role_ok is then unknown (None)."""
    agents = (await session.scalars(select(FinanceAgent).order_by(FinanceAgent.created_at))).all()
    try:
        people = {p["id"]: p for p in await identity.finance_agents()}
        available = True
    except IdentityUnavailable:
        people, available = {}, False
        log.warning("identity_unavailable", extra={"purpose": "finance_agent_names"})
    views = []
    for agent in agents:
        person = people.get(str(agent.user_id))
        views.append({**agent_view(agent, person), "role_ok": (person is not None) if available else None})
    return {"finance_agents": views, "identity_available": available}


# ---------------------------------------------------------------- views (JSON for the API)
def budget_view(budget: Budget | None) -> dict:
    amount, spent, committed = (budget.amount, budget.spent, budget.committed) if budget else (ZERO, ZERO, ZERO)
    available = amount - spent - committed   # section 3: available = budget - spent - committed
    return {"amount": str(amount), "spent": str(spent), "committed": str(committed), "available": str(available)}


def project_view(project: Project, budget: Budget | None = None, *, with_budget: bool = True) -> dict:
    view = {"project_code": project.project_code, "name": project.name,
            "partner_user_id": str(project.partner_user_id), "status": project.status}
    if with_budget:
        view["budget"] = budget_view(budget)
    return view


def task_view(task: Task, project: Project) -> dict:
    return {"project_code": project.project_code, "task_code": task.task_code, "name": task.name,
            "status": task.status}


def item_view(item: Item) -> dict:
    return {n: getattr(item, n) for n in ITEM_FIELDS}


def vendor_view(vendor: Vendor) -> dict:
    view = {n: _plain(getattr(vendor, n)) for n in VENDOR_FIELDS}
    view["rating"] = _plain(vendor.rating)
    return view


def vendor_item_view(mapping: VendorItem, vendor: Vendor, item: Item) -> dict:
    return {"vendor_code": vendor.vendor_code, "vendor_name": vendor.name, "item_code": item.item_code,
            "item_name": item.name, **{n: _plain(getattr(mapping, n)) for n in VENDOR_ITEM_FIELDS},
            "price_updated_at": _plain(mapping.price_updated_at)}


# ---------------------------------------------------------------- lists
async def list_projects(session: AsyncSession) -> list[dict]:
    rows = await session.execute(select(Project, Budget).outerjoin(Budget, Budget.project_id == Project.id)
                                 .order_by(Project.project_code))
    return [project_view(p, b) for p, b in rows.all()]


async def list_tasks(session: AsyncSession, project_code: str) -> list[dict]:
    project = await get_project(session, project_code)
    tasks = await session.scalars(select(Task).where(Task.project_id == project.id).order_by(Task.task_code))
    return [task_view(t, project) for t in tasks.all()]


async def list_items(session: AsyncSession) -> list[dict]:
    return [item_view(i) for i in (await session.scalars(select(Item).order_by(Item.item_code))).all()]


async def list_vendors(session: AsyncSession) -> list[dict]:
    return [vendor_view(v) for v in (await session.scalars(select(Vendor).order_by(Vendor.vendor_code))).all()]


async def list_vendor_items(session: AsyncSession) -> list[dict]:
    rows = await session.execute(
        select(VendorItem, Vendor, Item).join(Vendor, Vendor.id == VendorItem.vendor_id)
        .join(Item, Item.id == VendorItem.item_id).order_by(Vendor.vendor_code, Item.item_code))
    return [vendor_item_view(m, v, i) for m, v, i in rows.all()]


async def my_projects(session: AsyncSession, partner_id: uuid.UUID) -> list[dict]:
    """Section 8: only the partner's own projects, with project code, status and task codes (no budget, Q1)."""
    projects = (await session.scalars(select(Project).where(Project.partner_user_id == partner_id)
                                      .order_by(Project.project_code))).all()
    if not projects:
        return []
    tasks = (await session.scalars(select(Task).where(Task.project_id.in_([p.id for p in projects]))
                                   .order_by(Task.task_code))).all()
    by_project: dict[uuid.UUID, list[dict]] = {}
    for t in tasks:
        by_project.setdefault(t.project_id, []).append({"task_code": t.task_code, "name": t.name,
                                                       "status": t.status})
    return [{**project_view(p, with_budget=False), "tasks": by_project.get(p.id, [])} for p in projects]
