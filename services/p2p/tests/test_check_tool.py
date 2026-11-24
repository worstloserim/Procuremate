"""Check tool (P1.4): estimate from active vendor prices, project/task/owner checks, budget, money text."""
from decimal import Decimal

import pytest

from app.clients.identity import IdentityUnavailable
from app.tools import check as CHECK
from tests.purchase_data import make_item, make_project, make_vendor


def test_inr_uses_indian_grouping():
    assert CHECK.inr(Decimal("80000")) == "₹80,000"
    assert CHECK.inr(Decimal("120000")) == "₹1,20,000"
    assert CHECK.inr(Decimal("12345678.5")) == "₹1,23,45,678.50"
    assert CHECK.inr(Decimal("999")) == "₹999"
    assert CHECK.inr(Decimal("0")) == "₹0"


@pytest.mark.asyncio
async def test_estimate_is_highest_active_price_with_range(session):
    item = await make_item(session)
    await make_vendor(session, item, 72000, lead=3)
    await make_vendor(session, item, 80000, lead=7)
    await make_vendor(session, item, 99000, vendor_status="inactive")      # inactive vendor: not used
    await make_vendor(session, item, 95000, mapping_status="inactive")     # inactive mapping: not used

    est = await CHECK.estimate(session, item, Decimal("1.5"))
    assert not est.no_vendor
    assert est.total == Decimal("120000.00") and est.low == Decimal("108000.00")
    assert est.unit_high == Decimal("80000.00") and est.unit_low == Decimal("72000.00")
    assert [v["price"] for v in est.vendors] == [Decimal("80000.00"), Decimal("72000.00")]
    assert (est.lead_min, est.lead_max) == (3, 7)


@pytest.mark.asyncio
async def test_estimate_without_active_vendor_is_no_vendor(session):
    item = await make_item(session)
    await make_vendor(session, item, 500, vendor_status="inactive")
    est = await CHECK.estimate(session, item, Decimal("2"))
    assert est.no_vendor and est.total is None and est.vendors == []


@pytest.mark.asyncio
async def test_check_codes_says_exactly_which_code_is_wrong(session, identity):
    owner = identity.add("owner@company.com")
    project, task, _ = await make_project(session, owner)
    closed_project, closed_project_task, _ = await make_project(session, owner, status="closed")
    _, closed_task, _ = await make_project(session, owner, task_status="closed")
    other_project, other_task, _ = await make_project(session, owner)

    async def problem(p, t):
        result = await CHECK.check_codes(session, identity, p, t)
        assert isinstance(result, CHECK.CodeProblem), result
        return result.which, result.reason

    assert await problem("NOPE-1", task.task_code) == ("project", "not_found")
    assert await problem("", task.task_code) == ("project", "not_found")
    assert await problem(closed_project.project_code, closed_project_task.task_code) == ("project", "closed")
    assert await problem(project.project_code, "NOPE") == ("task", "not_found")
    # a task code is valid only under its own project (section 3)
    assert await problem(project.project_code, other_task.task_code) == ("task", "not_found")
    closed_parent = await session.get(type(project), closed_task.project_id)
    assert await problem(closed_parent.project_code, closed_task.task_code) == ("task", "closed")

    ok = await CHECK.check_codes(session, identity, f" {project.project_code.lower()} ", task.task_code.lower())
    assert isinstance(ok, CHECK.CodesOk) and ok.project.id == project.id and ok.task.id == task.id
    assert ok.owner["user_id"] == str(owner)


@pytest.mark.asyncio
async def test_owner_must_still_be_an_active_partner(session, identity):
    owner = identity.add("former@company.com")
    project, task, _ = await make_project(session, owner)
    identity.people[owner]["is_partner"] = False        # partner role revoked in Identity
    result = await CHECK.check_codes(session, identity, project.project_code, task.task_code)
    assert isinstance(result, CHECK.CodeProblem) and (result.which, result.reason) == ("project", "owner_not_partner")

    identity.people[owner]["is_partner"], identity.people[owner]["is_active"] = True, False
    result = await CHECK.check_codes(session, identity, project.project_code, task.task_code)
    assert isinstance(result, CHECK.CodeProblem) and result.reason == "owner_not_partner"


@pytest.mark.asyncio
async def test_check_codes_fails_closed_when_identity_is_down(session, identity):
    owner = identity.add("owner2@company.com")
    project, task, _ = await make_project(session, owner)
    identity.down = True
    with pytest.raises(IdentityUnavailable):
        await CHECK.check_codes(session, identity, project.project_code, task.task_code)


@pytest.mark.asyncio
async def test_budget_available_is_amount_minus_spent_minus_committed(session, identity):
    project, _, budget = await make_project(session, identity.add("b@company.com"), budget=Decimal("100000"))
    budget.spent, budget.committed = Decimal("30000"), Decimal("20000")
    await session.flush()

    exact = await CHECK.check_budget(session, project, Decimal("50000"))
    assert exact.ok and exact.available == Decimal("50000.00") and exact.shortfall == 0
    short = await CHECK.check_budget(session, project, Decimal("62500.50"))
    assert not short.ok and short.shortfall == Decimal("12500.50")
