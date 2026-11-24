"""P2P client (Batch P1.5): headers, no requester in any body, and how P2P answers become errors.
httpx MockTransport: nothing leaves the machine."""
import json

import httpx
import pytest

from app.clients.p2p import P2PClient, P2PRefused, P2PUnavailable

TEST_KEY = "test-service-key"   # the real key from the root .env is never used or printed in tests


def client(handler) -> tuple[P2PClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    c = P2PClient(transport=httpx.MockTransport(record))
    c._key = TEST_KEY
    return c, seen


def ok(body: dict, status: int = 200):
    return lambda request: httpx.Response(status, json=body)


@pytest.mark.asyncio
async def test_internal_calls_carry_token_and_service_key_and_never_the_requester():
    c, seen = client(ok({"requisition_id": "r1", "text": "Estimated cost ..."}, 201))
    await c.estimate("employee-token", request_id="chat-1", item_code="IT1", quantity="2", need_by="2099-01-01",
                     delivery_location=None)
    await c.codes("employee-token", "r1", "PRJ-101", "T01")
    await c.confirm("employee-token", "r1")
    for request in seen:
        assert request.url.path.startswith("/internal/")
        assert request.headers["authorization"] == "Bearer employee-token"
        assert request.headers["x-service-key"] == TEST_KEY
        body = json.loads(request.content or b"{}")
        assert not {"requester_id", "user_id", "requester"} & set(body)
    assert json.loads(seen[0].content) == {"request_id": "chat-1", "item_code": "IT1", "quantity": "2",
                                           "need_by": "2099-01-01"}   # no location: P2P uses the default


@pytest.mark.asyncio
async def test_my_views_use_only_the_employee_token():
    c, seen = client(ok({"tickets": [], "projects": []}))
    await c.my_tickets("tok")
    await c.my_projects("tok")
    assert [r.url.path for r in seen] == ["/my/tickets", "/my/projects"]
    assert all("x-service-key" not in r.headers for r in seen)


@pytest.mark.asyncio
async def test_item_search_sends_the_words_as_a_query():
    c, seen = client(ok({"items": [{"item_code": "IT1", "name": "Laptop"}]}))
    assert (await c.search_items("tok", "laptop"))[0]["item_code"] == "IT1"
    assert seen[0].url.params["q"] == "laptop"


@pytest.mark.asyncio
async def test_a_p2p_refusal_keeps_its_code_message_and_details():
    body = {"code": "wrong_code", "message": "Task code T99 does not exist under project PRJ-101.",
            "details": {"which": "task", "reason": "not_found"}}
    c, _ = client(ok(body, 422))
    with pytest.raises(P2PRefused) as error:
        await c.codes("tok", "r1", "PRJ-101", "T99")
    assert error.value.code == "wrong_code" and error.value.details["which"] == "task"
    assert "T99" in error.value.message


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body", [(503, {"code": "identity_unavailable", "message": "x"}),
                                         (500, {"code": "x", "message": "x"}),
                                         (401, {"code": "invalid_token", "message": "x"}),
                                         (403, {"code": "forbidden", "message": "Only the Chat service"})])
async def test_server_and_key_problems_mean_unavailable(status, body):
    c, _ = client(ok(body, status))
    with pytest.raises(P2PUnavailable):
        await c.my_tickets("tok")


@pytest.mark.asyncio
async def test_p2p_down_means_unavailable():
    def down(request):
        raise httpx.ConnectError("refused")
    c, _ = client(down)
    with pytest.raises(P2PUnavailable):
        await c.search_items("tok", "laptop")
