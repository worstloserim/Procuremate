"""Check tool (docs/P2P_DESIGN.md sections 4, 9, 10): fixed rules only, same answer every time.

P1.4:
  estimate()     stage 1: latest prices of ACTIVE vendors mapped to the item (active mapping too) x quantity.
                 The estimate is the HIGHEST price x quantity, and the range low-high is shown too
                 (owner decision Q1, 24 Nov). Prices exclude GST.
  check_codes()  stage 2: project exists and is active, task exists and is active under it, and the project
                 owner is an active partner (re-checked in Identity, fail closed). The owner is the approver
                 (owner correction, 24 Nov: NOT the requester's reporting partner).
  check_budget() stage 3: available = amount - spent - committed must cover the estimate.
Later batches add the 10% rule, quote scoring, three-way match and duplicate invoices.
"""
import logging
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.identity import IdentityClient
from app.masterdata import service as S
from app.models import Budget, Item, Project, Task, Vendor, VendorItem

log = logging.getLogger("p2p.check")
CENT = Decimal("0.01")


# ---------------------------------------------------------------- stage 1: estimate
@dataclass(frozen=True)
class Estimate:
    no_vendor: bool
    total: Decimal | None        # highest price x quantity (the estimate)
    low: Decimal | None          # lowest price x quantity
    unit_high: Decimal | None
    unit_low: Decimal | None
    vendors: list[dict]          # [{vendor_code, price, price_updated_at, lead_time_days}], highest price first
    lead_min: int | None
    lead_max: int | None


async def active_prices(session: AsyncSession, item: Item) -> list[dict]:
    rows = await session.execute(
        select(VendorItem, Vendor).join(Vendor, Vendor.id == VendorItem.vendor_id)
        .where(VendorItem.item_id == item.id, VendorItem.status == "active", Vendor.status == "active")
        .order_by(VendorItem.latest_price.desc(), Vendor.vendor_code))
    return [{"vendor_code": v.vendor_code, "price": m.latest_price, "lead_time_days": m.lead_time_days,
             "price_updated_at": m.price_updated_at.isoformat() if m.price_updated_at else None}
            for m, v in rows.all()]


def _money(amount: Decimal) -> Decimal:
    return amount.quantize(CENT, rounding=ROUND_HALF_UP)


async def estimate(session: AsyncSession, item: Item, quantity: Decimal) -> Estimate:
    """An inactive item never reaches here (the caller refuses it first)."""
    vendors = await active_prices(session, item)
    if not vendors:
        return Estimate(True, None, None, None, None, [], None, None)
    high, low = vendors[0]["price"], vendors[-1]["price"]
    leads = [v["lead_time_days"] for v in vendors if v["lead_time_days"] is not None]
    return Estimate(False, _money(high * quantity), _money(low * quantity), high, low, vendors,
                    min(leads) if leads else None, max(leads) if leads else None)


# ---------------------------------------------------------------- stage 2: project and task codes
@dataclass(frozen=True)
class CodeProblem:
    which: str       # project | task
    reason: str      # not_found | closed | owner_not_partner
    message: str


@dataclass(frozen=True)
class CodesOk:
    project: Project
    task: Task
    owner: dict      # Identity hierarchy answer of the project owner (the approving partner)


async def check_codes(session: AsyncSession, identity: IdentityClient, project_code: str,
                      task_code: str) -> CodesOk | CodeProblem:
    """Says exactly which code is wrong (section 4 stage 2). IdentityUnavailable is NOT caught (fail closed)."""
    project_code, task_code = (project_code or "").strip().upper(), (task_code or "").strip().upper()
    project = await S.find_project(session, project_code) if project_code else None
    if project is None:
        return CodeProblem("project", "not_found", f"Project code {project_code or '(empty)'} does not exist. "
                                                   "Please check the project code.")
    if project.status != "active":
        return CodeProblem("project", "closed", f"Project {project.project_code} is closed. "
                                                "Please use an active project code.")
    task = await S.find_task(session, project.id, task_code) if task_code else None
    if task is None:
        return CodeProblem("task", "not_found", f"Task code {task_code or '(empty)'} does not exist under project "
                                                f"{project.project_code}. Please check the task code.")
    if task.status != "active":
        return CodeProblem("task", "closed", f"Task {task.task_code} under project {project.project_code} is "
                                             "closed. Please use an active task code.")
    owner = await identity.hierarchy(project.partner_user_id)
    if owner is None or not owner.get("is_active") or not owner.get("is_partner"):
        # CLAUDE.md open item: the owner lost the partner role. Finance support / data admin fixes the owner.
        return CodeProblem("project", "owner_not_partner",
                           f"The owner of project {project.project_code} is no longer an active partner, so nobody "
                           "can approve it. Please contact finance support or the data admin.")
    return CodesOk(project, task, owner)


# ---------------------------------------------------------------- stage 3: budget
@dataclass(frozen=True)
class BudgetResult:
    ok: bool
    available: Decimal
    shortfall: Decimal       # 0 when ok


async def check_budget(session: AsyncSession, project: Project, amount: Decimal) -> BudgetResult:
    """available = budget - spent - committed (section 3). The budget row is locked until commit, so a
    payment or PO (later batches) cannot change it between this check and the save."""
    budget: Budget | None = await S.get_budget(session, project.id, lock=True)
    available = (budget.amount - budget.spent - budget.committed) if budget else Decimal("0.00")
    shortfall = max(amount - available, Decimal("0.00"))
    return BudgetResult(shortfall == 0, available, shortfall)


# ---------------------------------------------------------------- money text
def inr(amount: Decimal) -> str:
    """Indian grouping: 120000 -> ₹1,20,000; 80000.5 -> ₹80,000.50."""
    whole, _, paise = f"{_money(amount):.2f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    text = ",".join(groups + [tail])
    return f"₹{text}" + ("" if paise == "00" else f".{paise}")
