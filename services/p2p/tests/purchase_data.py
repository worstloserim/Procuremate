"""Test data for the purchase flow and tickets (P1.4). Everything is written in the test's rolled-back
transaction, with random codes so tests never clash with each other or with dev data."""
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select, update

from app.models import (Budget, FinanceAgent, Item, OutboxEvent, Project, Task, Vendor, VendorItem)


def tag() -> str:
    return uuid.uuid4().hex[:6].upper()


TOMORROW = (date.today() + timedelta(days=1)).isoformat()


@dataclass
class World:
    partner: uuid.UUID       # owns the project (the approver)
    manager: uuid.UUID
    employee: uuid.UUID      # reports to `partner` through `manager`
    project: Project
    task: Task
    item: Item
    budget: Budget


async def make_item(session, *, status="active", name=None) -> Item:
    item = Item(item_code=f"IT{tag()}", name=name or f"Laptop {tag()}", unit="each", item_type="goods",
                status=status)
    session.add(item)
    await session.flush()
    return item


async def make_vendor(session, item: Item, price, *, vendor_status="active", mapping_status="active",
                      lead=None) -> Vendor:
    vendor = Vendor(vendor_code=f"VT{tag()}", name=f"Vendor {tag()}", status=vendor_status)
    session.add(vendor)
    await session.flush()
    session.add(VendorItem(vendor_id=vendor.id, item_id=item.id, latest_price=Decimal(str(price)),
                           lead_time_days=lead, status=mapping_status))
    await session.flush()
    return vendor


async def make_project(session, owner: uuid.UUID, *, budget=Decimal("1000000"), status="active",
                       task_status="active") -> tuple[Project, Task, Budget]:
    project = Project(project_code=f"PR{tag()}", name="Fit-out", partner_user_id=owner, status=status)
    session.add(project)
    await session.flush()
    task = Task(project_id=project.id, task_code=f"T{tag()}", name="Furniture", status=task_status)
    row = Budget(project_id=project.id, amount=Decimal(str(budget)), spent=Decimal("0"), committed=Decimal("0"))
    session.add_all([task, row])
    await session.flush()
    return project, task, row


async def make_world(session, identity, *, prices=(72000, 80000, 75000), budget=Decimal("1000000")) -> World:
    partner = identity.add(f"partner{tag()}@company.com")
    manager = identity.add_employee(f"manager{tag()}@company.com", reporting_partner=partner)
    employee = identity.add_employee(f"emp{tag()}@company.com", reporting_partner=partner, reporting_manager=manager)
    project, task, row = await make_project(session, partner, budget=budget)
    item = await make_item(session)
    for i, price in enumerate(prices):
        await make_vendor(session, item, price, lead=5 + i)
    return World(partner, manager, employee, project, task, item, row)


async def only_these_agents(session) -> None:
    """Mark every finance agent already in the dev database away (rolled back after the test), so assignment
    tests see only the agents they create."""
    await session.execute(update(FinanceAgent).values(status="away"))


async def make_agent(session, identity, *, status="active", skill=True, role=True) -> uuid.UUID:
    user_id = identity.add(f"agent{tag()}@company.com", partner=False, agent=role)
    session.add(FinanceAgent(user_id=user_id, status=status, p2p_skill=skill))
    await session.flush()
    return user_id


def request_body(world: World, **extra) -> dict:
    return {"request_id": f"req-{uuid.uuid4()}", "item_code": world.item.item_code, "quantity": "2",
            "need_by": TOMORROW, "delivery_location": "Mumbai office", **extra}


async def events(session, event_type: str, **match) -> list[dict]:
    rows = (await session.scalars(select(OutboxEvent).where(OutboxEvent.event_type == event_type)
                                  .order_by(OutboxEvent.id))).all()
    return [e.payload for e in rows if all(e.payload.get(k) == v for k, v in match.items())]
