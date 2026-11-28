"""P1.3c: delivery and penalty terms, finance agents (docs/P2P_DESIGN.md sections 3 and 5).
Real PostgreSQL inside a rolled-back transaction; Identity is the FakeIdentity from conftest."""
import uuid

import pytest
from sqlalchemy import func, select

from app.api.master_data import get_identity
from app.main import app
from app.masterdata import service as S
from app.models import FinanceAgent, OutboxEvent, PenaltyTerms
from tests.conftest import FakeIdentity
from tests.test_master_api import api, tag  # noqa: F401  (api is a fixture)


async def events(session, entity: str, code: str, after_id: int = 0) -> list[dict]:
    """after_id: only events of this test (the dev database may hold committed ones from manual use)."""
    rows = (await session.scalars(select(OutboxEvent).where(OutboxEvent.event_type == "p2p.master_data_changed",
                                                            OutboxEvent.id > after_id)
                                  .order_by(OutboxEvent.id))).all()
    return [e.payload for e in rows if e.payload["entity"] == entity and e.payload["code"] == code]


async def clear_default(session):
    """The real database may already hold a default row (from manual tests). This removes it ONLY inside the
    test's transaction, which is always rolled back, so the real row is untouched."""
    await session.execute(PenaltyTerms.__table__.delete().where(PenaltyTerms.vendor_id.is_(None)))


async def new_vendor(client) -> dict:
    r = await client.post("/master/vendors", json={"name": f"Terms Vendor {tag()}", "vendor_code": f"V{tag()}"})
    assert r.status_code == 201, r.text
    return r.json()["vendor"]


# ---------------------------------------------------------------- who may call
@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["employee", "procurement", "partner", "finance_support_agent"])
async def test_only_data_admin(api, role):
    client = api(role)
    for path in ("/master/penalty-terms", "/master/finance-agents", "/master/finance-agent-candidates",
                 "/master/company", "/master/mailbox"):
        assert (await client.get(path)).status_code == 403, path
    assert (await client.put("/master/penalty-terms/default", json={})).status_code == 403
    assert (await client.post("/master/finance-agents", json={"user_id": str(uuid.uuid4())})).status_code == 403
    assert (await client.put("/master/company", json={})).status_code == 403
    assert (await client.put("/master/mailbox", json={})).status_code == 403


# ---------------------------------------------------------------- penalty terms
@pytest.mark.asyncio
async def test_default_terms_create_update_and_audit(api, session):
    await clear_default(session)
    start = await session.scalar(select(func.max(OutboxEvent.id))) or 0
    admin = api("data_admin")
    r = await admin.put("/master/penalty-terms/default", json={"penalty_pct_per_day": "0.5",
                                                               "max_penalty_pct": 10, "grace_days": 2})
    assert r.status_code == 200, r.text
    assert r.json()["action"] == "created"
    assert r.json()["penalty_terms"] == {"vendor_code": None, "vendor_name": None, "penalty_pct_per_day": "0.50",
                                         "max_penalty_pct": "10.00", "grace_days": 2, "status": "active"}

    again = await admin.put("/master/penalty-terms/default", json={"penalty_pct_per_day": "0.50"})
    assert again.json()["action"] == "unchanged"                           # rule 12: no second event
    r = await admin.put("/master/penalty-terms/default", json={"grace_days": 3})
    assert r.json()["action"] == "updated"

    found = await events(session, "penalty_terms", "DEFAULT", after_id=start)
    assert [e["action"] for e in found] == ["created", "updated"]
    assert found[1]["old"] == {"grace_days": 2} and found[1]["new"] == {"grace_days": 3}


@pytest.mark.asyncio
async def test_new_default_needs_both_percentages(api, session):
    await clear_default(session)
    r = await api("data_admin").put("/master/penalty-terms/default", json={"grace_days": 1})
    assert r.status_code == 422
    assert {e["field"] for e in r.json()["details"]["errors"]} == {"penalty_pct_per_day", "max_penalty_pct"}


@pytest.mark.asyncio
@pytest.mark.parametrize("body,field", [
    ({"penalty_pct_per_day": 0, "max_penalty_pct": 10}, "penalty_pct_per_day"),
    ({"penalty_pct_per_day": 1, "max_penalty_pct": 101}, "max_penalty_pct"),
    ({"penalty_pct_per_day": "0.555", "max_penalty_pct": 10}, "penalty_pct_per_day"),
    ({"penalty_pct_per_day": 1, "max_penalty_pct": 10, "grace_days": -1}, "grace_days"),
    ({"penalty_pct_per_day": 1, "max_penalty_pct": 10, "status": "inactive"}, "status"),   # default stays on
])
async def test_bad_terms_are_422(api, session, body, field):
    await clear_default(session)
    r = await api("data_admin").put("/master/penalty-terms/default", json=body)
    assert r.status_code == 422
    assert field in {e["field"] for e in r.json()["details"]["errors"]}


@pytest.mark.asyncio
async def test_per_day_may_not_be_greater_than_maximum(api, session):
    """Addition 1 (owner, 24 Nov): penalty_pct_per_day > max_penalty_pct is 422, also on a partial update."""
    await clear_default(session)
    admin = api("data_admin")
    r = await admin.put("/master/penalty-terms/default", json={"penalty_pct_per_day": 6, "max_penalty_pct": 5})
    assert r.status_code == 422
    assert r.json()["details"]["errors"] == [{"field": "penalty_pct_per_day",
                                              "message": "must not be greater than the maximum penalty (5.00%)"}]
    ok = await admin.put("/master/penalty-terms/default", json={"penalty_pct_per_day": 5, "max_penalty_pct": 5})
    assert ok.status_code == 200                                          # equal is allowed
    r = await admin.put("/master/penalty-terms/default", json={"max_penalty_pct": 4})   # partial: per-day 5 > 4
    assert r.status_code == 422 and r.json()["details"]["errors"][0]["field"] == "penalty_pct_per_day"


@pytest.mark.asyncio
async def test_vendor_override_and_terms_for_vendor(api, session):
    await clear_default(session)
    admin = api("data_admin")
    vendor = await new_vendor(admin)
    code = vendor["vendor_code"]
    await admin.put("/master/penalty-terms/default", json={"penalty_pct_per_day": 0.5, "max_penalty_pct": 10})
    r = await admin.put(f"/master/penalty-terms/vendors/{code.lower()}",
                        json={"penalty_pct_per_day": 1, "max_penalty_pct": 5})
    assert r.status_code == 200 and r.json()["penalty_terms"]["vendor_code"] == code

    listed = (await admin.get("/master/penalty-terms")).json()
    assert listed["default"]["max_penalty_pct"] == "10.00"
    assert [v["vendor_code"] for v in listed["vendors"] if v["vendor_code"] == code] == [code]

    vendor_id = (await S.get_vendor(session, code)).id
    assert (await S.terms_for_vendor(session, vendor_id)).max_penalty_pct == 5          # its own terms
    r = await admin.put(f"/master/penalty-terms/vendors/{code}", json={"status": "inactive"})
    assert r.json()["penalty_terms"]["status"] == "inactive"                             # never deleted
    assert (await S.terms_for_vendor(session, vendor_id)).vendor_id is None              # back to the default
    assert len(await events(session, "penalty_terms", code)) == 2

    assert (await admin.put("/master/penalty-terms/vendors/NOPE-X", json={})).status_code == 404


# ---------------------------------------------------------------- finance agents
@pytest.mark.asyncio
async def test_add_agent_checks_the_role_in_identity(api, identity, session):
    admin = api("data_admin")
    agent = identity.add_agent(f"anita{tag()}@company.com")
    r = await admin.post("/master/finance-agents", json={"user_id": str(agent)})
    assert r.status_code == 201, r.text
    assert r.json()["finance_agent"]["status"] == "active" and r.json()["finance_agent"]["p2p_skill"] is True
    assert ("hierarchy", agent) in identity.calls

    again = await admin.post("/master/finance-agents", json={"user_id": str(agent)})
    assert again.json()["action"] == "unchanged"
    clash = await admin.post("/master/finance-agents", json={"user_id": str(agent), "status": "away"})
    assert clash.status_code == 409

    found = await events(session, "finance_agent", str(agent))
    assert found == [{"entity": "finance_agent", "code": str(agent), "action": "created", "old": None,
                      "new": {"status": "active", "p2p_skill": True}, "changed_by": found[0]["changed_by"]}]


@pytest.mark.asyncio
async def test_not_an_agent_or_unknown_is_422(api, identity, session):
    admin = api("data_admin")
    plain = identity.add(f"ravi{tag()}@company.com", partner=False)
    left = identity.add_agent(f"left{tag()}@company.com", active=False)
    for user in (plain, left, uuid.uuid4()):
        r = await admin.post("/master/finance-agents", json={"user_id": str(user)})
        assert r.status_code == 422 and r.json()["code"] == "not_finance_agent"
        assert await session.get(FinanceAgent, user) is None
    r = await admin.post("/master/finance-agents", json={"user_id": "not-a-uuid"})
    assert r.status_code == 422 and r.json()["code"] == "invalid_fields"


@pytest.mark.asyncio
async def test_identity_down_is_503_and_nothing_saved(api, session):
    down = FakeIdentity(down=True)
    app.dependency_overrides[get_identity] = lambda: down
    user = uuid.uuid4()
    r = await api("data_admin").post("/master/finance-agents", json={"user_id": str(user)})
    assert r.status_code == 503 and r.json()["code"] == "identity_unavailable"
    assert await session.get(FinanceAgent, user) is None
    assert await events(session, "finance_agent", str(user)) == []


@pytest.mark.asyncio
async def test_away_needs_no_identity_but_back_to_active_does(api, identity, session):
    admin = api("data_admin")
    agent = identity.add_agent(f"anita{tag()}@company.com")
    await admin.post("/master/finance-agents", json={"user_id": str(agent)})

    identity.down = True
    r = await admin.put(f"/master/finance-agents/{agent}", json={"status": "away", "p2p_skill": "no"})
    assert r.status_code == 200 and r.json()["finance_agent"] == {
        "user_id": str(agent), "status": "away", "p2p_skill": False, "full_name": None, "email": None}

    r = await admin.put(f"/master/finance-agents/{agent}", json={"status": "active"})
    assert r.status_code == 503                                            # fail closed
    identity.down = False
    identity.people[agent]["is_finance_agent"] = False                     # role revoked meanwhile
    r = await admin.put(f"/master/finance-agents/{agent}", json={"status": "active"})
    assert r.status_code == 422 and r.json()["code"] == "not_finance_agent"
    assert (await session.get(FinanceAgent, agent)).status == "away"

    assert (await admin.put(f"/master/finance-agents/{uuid.uuid4()}", json={})).status_code == 404
    assert (await admin.put(f"/master/finance-agents/{agent}", json={"status": "gone"})).status_code == 422


@pytest.mark.asyncio
async def test_list_shows_names_and_flags_a_lost_role(api, identity, session):
    admin = api("data_admin")
    keep = identity.add_agent(f"keep{tag()}@company.com")
    lost = identity.add_agent(f"lost{tag()}@company.com")
    for user in (keep, lost):
        await admin.post("/master/finance-agents", json={"user_id": str(user)})
    identity.people[lost]["is_finance_agent"] = False

    body = (await admin.get("/master/finance-agents")).json()
    assert body["identity_available"] is True
    rows = {a["user_id"]: a for a in body["finance_agents"]}
    assert rows[str(keep)]["role_ok"] is True and rows[str(keep)]["full_name"].startswith("Keep")
    assert rows[str(lost)]["role_ok"] is False and rows[str(lost)]["full_name"] is None

    candidates = (await admin.get("/master/finance-agent-candidates")).json()["candidates"]
    assert [c["id"] for c in candidates] == [str(keep)]

    identity.down = True
    body = (await admin.get("/master/finance-agents")).json()                # reading still works
    assert body["identity_available"] is False
    assert all(a["role_ok"] is None for a in body["finance_agents"])
    assert (await admin.get("/master/finance-agent-candidates")).status_code == 503
