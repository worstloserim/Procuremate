"""P1.5 fixes: word search for items (plurals) and changing the delivery address until the ticket is raised."""
import uuid

import pytest
from sqlalchemy import update

from app.api.internal import query_words, word_forms
from app.models import Item, Requisition
from tests.purchase_data import events, make_item, make_world, request_body
from tests.test_purchase_api import KEY, api, raise_rt  # noqa: F401  (api is a fixture)


async def only_these_items(session) -> None:
    """Hide every item already in the dev database (rolled back after the test)."""
    await session.execute(update(Item).values(status="inactive"))


async def search(api, q: str) -> list[str]:  # noqa: F811
    r = await api("employee").get("/internal/items/search", params={"q": q}, headers=KEY)
    assert r.status_code == 200, r.text
    return [i["name"] for i in r.json()["items"]]


def test_word_forms_and_words():
    assert "laptop" in word_forms("laptops")
    assert {"box", "boxe"} <= word_forms("boxes")
    assert word_forms("ac") == {"ac"}
    assert query_words("  Dell   Laptops ") == ["dell", "laptops"]
    assert query_words("2 laptops") == ["laptops"]


@pytest.mark.asyncio
async def test_plural_and_several_words_find_the_item(api, session):  # noqa: F811
    await only_these_items(session)
    for name in ("Laptop", "AC repair", "Laptop Dell 5440", "Office chair"):
        await make_item(session, name=name)
    assert sorted(await search(api, "laptops")) == ["Laptop", "Laptop Dell 5440"]
    assert await search(api, "AC repairs") == ["AC repair"]
    assert await search(api, "dell laptops") == ["Laptop Dell 5440"]
    assert await search(api, "printer cartridges") == []
    assert await search(api, "50%_\\") == []          # wildcards are escaped, not used as patterns


@pytest.mark.asyncio
async def test_search_still_returns_at_most_ten(api, session):  # noqa: F811
    await only_these_items(session)
    for n in range(12):
        await make_item(session, name=f"Chair {n:02d}")
    assert len(await search(api, "chairs")) == 10


async def _estimate(api, w) -> str:  # noqa: F811
    r = await api("employee", user_id=w.employee).post("/internal/requests/estimate", json=request_body(w),
                                                       headers=KEY)
    assert r.status_code == 201, r.text
    return r.json()["requisition_id"]


HOME = "Flat 12, Green Park, Delhi 110016"


@pytest.mark.asyncio
async def test_delivery_change_keeps_the_codes_and_the_event_has_no_address(api, session, identity):  # noqa: F811
    w = await make_world(session, identity)
    rid = await _estimate(api, w)
    chat = api("employee", user_id=w.employee)
    r = await chat.post(f"/internal/requests/{rid}/codes", headers=KEY,
                        json={"project_code": w.project.project_code, "task_code": w.task.task_code})
    assert r.json()["status"] == "codes_ok"
    r = await chat.patch(f"/internal/requests/{rid}/delivery", headers=KEY, json={"delivery_location": HOME})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["delivery_location"] == HOME and body["status"] == "codes_ok"
    assert body["project_code"] == w.project.project_code and body["text"] == f"Delivery address updated to {HOME}."
    [event] = await events(session, "p2p.request_updated", requisition_id=rid)
    assert event["field"] == "delivery_location"
    assert "Green Park" not in str(event)                  # never the address itself


@pytest.mark.asyncio
async def test_delivery_change_rules(api, session, identity):  # noqa: F811
    w = await make_world(session, identity)
    rid = await _estimate(api, w)
    me = api("employee", user_id=w.employee)
    # same field rule as stage 1
    r = await me.patch(f"/internal/requests/{rid}/delivery", headers=KEY, json={"delivery_location": "x" * 301})
    assert r.status_code == 422 and r.json()["code"] == "invalid_fields"
    r = await me.patch(f"/internal/requests/{rid}/delivery", headers=KEY, json={"delivery_location": "  "})
    assert r.status_code == 422
    # service key needed; someone else's request looks missing
    assert (await me.patch(f"/internal/requests/{rid}/delivery", json={"delivery_location": HOME})).status_code == 403
    other = api("employee")
    r = await other.patch(f"/internal/requests/{rid}/delivery", headers=KEY, json={"delivery_location": HOME})
    assert r.status_code == 404


@pytest.mark.asyncio
async def test_after_the_ticket_is_raised_the_address_is_not_changed_here(api, session, identity):  # noqa: F811
    w = await make_world(session, identity)
    answer = await raise_rt(api, w)
    rid = answer["requisition_id"]
    r = await api("employee", user_id=w.employee).patch(f"/internal/requests/{rid}/delivery", headers=KEY,
                                                        json={"delivery_location": HOME})
    assert r.status_code == 409 and r.json()["code"] == "already_submitted"
    req = await session.get(Requisition, uuid.UUID(rid))
    assert req.delivery_location == "Mumbai office"
    assert await events(session, "p2p.request_updated", requisition_id=rid) == []
