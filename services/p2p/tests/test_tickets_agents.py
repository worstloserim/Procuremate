"""P1.5: GET /tickets/agents, the choices for the Reassign dropdown on the P2P tickets page."""
import pytest

from tests.purchase_data import make_agent, only_these_agents
from tests.test_purchase_api import api  # noqa: F401  (fixture)


@pytest.mark.asyncio
async def test_agent_gets_active_p2p_agents_whose_role_identity_confirms(api, session, identity):  # noqa: F811
    await only_these_agents(session)
    ok = await make_agent(session, identity)
    away = await make_agent(session, identity, status="away")
    no_skill = await make_agent(session, identity, skill=False)
    role_gone = await make_agent(session, identity, role=False)

    r = await api("finance_support_agent").get("/tickets/agents")
    assert r.status_code == 200, r.text
    ids = [a["user_id"] for a in r.json()["agents"]]
    assert str(ok) in ids
    for other in (away, no_skill, role_gone):
        assert str(other) not in ids
    mine = next(a for a in r.json()["agents"] if a["user_id"] == str(ok))
    assert mine["full_name"] and mine["email"].endswith("@company.com")


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["procurement", "employee", "data_admin"])
async def test_only_finance_agents_may_list_reassign_choices(api, role):  # noqa: F811
    assert (await api(role).get("/tickets/agents")).status_code == 403


@pytest.mark.asyncio
async def test_identity_down_gives_503_not_an_unchecked_list(api, session, identity):  # noqa: F811
    await make_agent(session, identity)
    identity.down = True
    r = await api("finance_support_agent").get("/tickets/agents")
    assert r.status_code == 503 and r.json()["code"] == "identity_unavailable"
