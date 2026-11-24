"""IdentityClient: right headers, 404 = no such user, anything broken = IdentityUnavailable (fail closed)."""
import os
import uuid

import httpx
import pytest
from ff_observability.request_id import set_request_id

from app.clients.identity import IdentityClient, IdentityUnavailable

TEST_SERVICE_KEY = os.environ["INTERNAL_SERVICE_KEY"]   # the test value set in conftest.py


def client_with(handler) -> IdentityClient:
    return IdentityClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_hierarchy_sends_the_service_key_and_request_id():
    seen = {}
    user_id = uuid.uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"], seen["headers"] = request.url.path, request.headers
        return httpx.Response(200, json={"user_id": str(user_id), "is_active": True, "is_partner": True})

    set_request_id("req-123")
    try:
        person = await client_with(handler).hierarchy(user_id)
    finally:
        set_request_id("-")
    assert person["is_partner"] is True
    assert seen["path"] == f"/internal/users/{user_id}/hierarchy"
    assert seen["headers"]["X-Service-Key"] == TEST_SERVICE_KEY
    assert seen["headers"]["X-Request-ID"] == "req-123"


@pytest.mark.asyncio
async def test_unknown_user_is_none():
    assert await client_with(lambda r: httpx.Response(404, json={})).hierarchy(uuid.uuid4()) is None


@pytest.mark.asyncio
async def test_partners_list():
    body = {"partners": [{"id": str(uuid.uuid4()), "full_name": "Priya", "email": "priya@company.com"}]}
    partners = await client_with(lambda r: httpx.Response(200, json=body)).partners()
    assert partners == body["partners"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [500, 503, 401, 403])
async def test_errors_and_a_refused_key_mean_unavailable(status):
    with pytest.raises(IdentityUnavailable):
        await client_with(lambda r: httpx.Response(status, json={})).hierarchy(uuid.uuid4())
    with pytest.raises(IdentityUnavailable):
        await client_with(lambda r: httpx.Response(status, json={})).partners()


@pytest.mark.asyncio
async def test_connection_error_means_unavailable():
    def handler(request):
        raise httpx.ConnectError("refused")
    with pytest.raises(IdentityUnavailable):
        await client_with(handler).hierarchy(uuid.uuid4())
