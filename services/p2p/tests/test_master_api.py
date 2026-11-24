"""Routes: who may call what (deny by default), error shapes, and /my/projects shows only own projects.
The app uses the test's rolled-back session and a fake Identity."""
import uuid

import httpx
import pytest
import pytest_asyncio
from ff_auth import RoleGrant, UserPrincipal

from app.api.master_data import get_identity
from app.core.auth import auth
from app.db import get_session
from app.main import app
from app.models import OutboxEvent
from tests.conftest import FakeIdentity


def principal(user_id, *roles):
    return UserPrincipal(user_id, "t@company.com", None, tuple(RoleGrant(r, "global") for r in roles), "t")


@pytest_asyncio.fixture
async def api(session, identity):
    """api(*roles, user_id=None) -> async client signed in with those roles. api() = no token."""
    async def same_session():
        yield session

    app.dependency_overrides[get_session] = same_session
    app.dependency_overrides[get_identity] = lambda: identity
    clients = []

    def make(*roles, user_id=None):
        if roles:
            uid = user_id or uuid.uuid4()
            app.dependency_overrides[auth.current_user] = lambda: principal(uid, *roles)
        else:
            app.dependency_overrides.pop(auth.current_user, None)
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        clients.append(client)
        return client

    yield make
    for client in clients:
        await client.aclose()
    app.dependency_overrides.clear()


def tag() -> str:
    return uuid.uuid4().hex[:6].upper()


async def make_project(client, identity, code=None, partner=None):
    partner = partner or identity.add(f"p{tag()}@company.com")
    r = await client.post("/master/projects", json={"project_code": code or f"P{tag()}", "name": "Fit-out",
                                                     "partner_user_id": str(partner), "budget": 1000})
    assert r.status_code == 201, r.text
    return r.json()["project"], partner


@pytest.mark.asyncio
async def test_no_token_is_401(api):
    for path in ("/master/projects", "/master/vendors", "/my/projects"):
        assert (await api().get(path)).status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["employee", "procurement", "partner", "finance_support_agent"])
async def test_only_data_admin_edits_projects_tasks_items(api, role):
    client = api(role)
    assert (await client.get("/master/projects")).status_code == 403
    assert (await client.post("/master/projects", json={})).status_code == 403
    assert (await client.put("/master/projects/P1/budget", json={"amount": 1})).status_code == 403
    assert (await client.post("/master/projects/P1/tasks", json={})).status_code == 403
    assert (await client.post("/master/items", json={})).status_code == 403
    assert (await client.get("/master/partners")).status_code == 403
    r = await client.post("/master/import/projects", files={"file": ("p.csv", b"x")})
    assert r.status_code == 403 and r.json()["code"] == "forbidden"


@pytest.mark.asyncio
async def test_procurement_works_on_vendors_and_mappings_only(api):
    client = api("procurement")
    r = await client.post("/master/vendors", json={"name": f"Proc Vendor {tag()}"})
    assert r.status_code == 201 and r.json()["vendor"]["vendor_code"].startswith("V")
    assert (await client.get("/master/vendors")).status_code == 200
    assert (await client.get("/master/vendor-items")).status_code == 200
    assert (await client.get("/master/items")).status_code == 200             # read items to map them
    assert (await client.post("/master/items", json={"item_code": "X1", "name": "X",
                                                     "item_type": "goods"})).status_code == 403
    assert (await client.get("/master/import/vendors/template")).status_code == 200
    assert (await client.get("/master/import/items/template")).status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["employee", "partner"])
async def test_others_cannot_touch_vendors(api, role):
    client = api(role)
    assert (await client.get("/master/vendors")).status_code == 403
    assert (await client.post("/master/vendors", json={"name": "X"})).status_code == 403
    assert (await client.post("/master/vendor-items", json={"vendor_code": "V1", "item_code": "I1",
                                                            "latest_price": 1})).status_code == 403


@pytest.mark.asyncio
async def test_data_admin_project_flow_and_error_shapes(api, identity, session):
    admin = api("data_admin")
    project, partner = await make_project(admin, identity)
    code = project["project_code"]
    assert project["budget"] == {"amount": "1000.00", "spent": "0.00", "committed": "0.00", "available": "1000.00"}

    employee = identity.add(f"e{tag()}@company.com", partner=False)
    r = await admin.put(f"/master/projects/{code}", json={"partner_user_id": str(employee)})
    assert r.status_code == 422 and r.json()["code"] == "owner_not_partner" and "request_id" in r.json()

    r = await admin.post("/master/projects", json={"project_code": "bad code", "name": "",
                                                   "partner_user_id": str(partner)})
    assert r.status_code == 422 and r.json()["code"] == "invalid_fields"
    assert {e["field"] for e in r.json()["details"]["errors"]} == {"project_code", "name"}

    r = await admin.post("/master/projects", json={"project_code": code, "name": "Other",
                                                   "partner_user_id": str(partner)})
    assert r.status_code == 409 and r.json()["code"] == "already_exists"

    r = await admin.post("/master/projects", json={"project_code": "X1", "name": "X",
                                                   "partner_user_id": str(partner), "colour": "red"})
    assert r.status_code == 422                                                 # unknown field

    r = await admin.put(f"/master/projects/{code}/budget", json={"amount": "2500.5"})
    assert r.status_code == 200 and r.json()["budget"]["available"] == "2500.50"

    r = await admin.post(f"/master/projects/{code}/tasks", json={"task_code": "t1", "name": "Design"})
    assert r.status_code == 201 and r.json()["task"]["task_code"] == "T1"
    assert (await admin.get(f"/master/projects/{code}/tasks")).json()["tasks"][0]["name"] == "Design"
    assert (await admin.get("/master/projects/NOPE-XYZ/tasks")).status_code == 404

    listed = (await admin.get("/master/projects")).json()["projects"]
    assert any(p["project_code"] == code for p in listed)


@pytest.mark.asyncio
async def test_identity_down_is_503_and_nothing_saved(api, session):
    down = FakeIdentity(down=True)
    app.dependency_overrides[get_identity] = lambda: down
    admin = api("data_admin")
    code = f"P{tag()}"
    r = await admin.post("/master/projects", json={"project_code": code, "name": "X",
                                                   "partner_user_id": str(uuid.uuid4())})
    assert r.status_code == 503 and r.json()["code"] == "identity_unavailable"
    assert (await admin.get("/master/partners")).status_code == 503
    assert not [p for p in (await admin.get("/master/projects")).json()["projects"] if p["project_code"] == code]


@pytest.mark.asyncio
async def test_partners_dropdown(api, identity):
    pid = identity.add(f"pick{tag()}@company.com")
    identity.add(f"emp{tag()}@company.com", partner=False)
    r = await api("data_admin").get("/master/partners")
    assert r.status_code == 200 and [p["id"] for p in r.json()["partners"]] == [str(pid)]


@pytest.mark.asyncio
async def test_csv_upload_route(api, identity, session):
    t = tag()
    identity.add(f"csv{t}@company.com")
    admin = api("data_admin")
    body = f"project_code,name,partner_email,status,budget\r\nC{t},Csv,csv{t}@company.com,active,10\r\n".encode()
    r = await admin.post("/master/import/projects", files={"file": ("folder/projects.csv", body, "text/csv")})
    assert r.status_code == 200 and r.json()["created"] == 1, r.text

    bad = b"project_code,name,partner_email,status,budget\r\n,,,,\r\nx y,X,a@b.example,active,1\r\n"
    r = await admin.post("/master/import/projects", files={"file": ("p.csv", bad, "text/csv")})
    assert r.status_code == 422 and r.json()["code"] == "csv_invalid"
    assert all({"row", "column", "message"} <= set(e) for e in r.json()["errors"])

    r = await admin.post("/master/import/budgets", files={"file": ("p.csv", body, "text/csv")})
    assert r.status_code == 404 and r.json()["code"] == "unknown_entity"
    r = await admin.get("/master/import/projects/template")
    assert r.status_code == 200 and r.text.startswith("project_code,name,partner_email")


@pytest.mark.asyncio
async def test_my_projects_only_own_and_only_partners(api, identity, session):
    admin = api("data_admin")
    mine, partner = await make_project(admin, identity)
    await make_project(admin, identity)                                          # another partner's
    await admin.post(f"/master/projects/{mine['project_code']}/tasks", json={"task_code": "T1", "name": "A"})

    r = await api("employee", "partner", user_id=partner).get("/my/projects")
    assert r.status_code == 200
    projects = r.json()["projects"]
    assert [p["project_code"] for p in projects] == [mine["project_code"]]
    assert projects[0]["tasks"] == [{"task_code": "T1", "name": "A", "status": "active"}]
    assert "budget" not in projects[0]                                         # Q1: no budget for now

    r = await api("employee", user_id=partner).get("/my/projects")              # token without partner role
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_vendor_and_mapping_routes(api, session):
    admin = api("data_admin")
    t = tag()
    assert (await admin.post("/master/items", json={"item_code": f"I{t}", "name": "Laptop",
                                                    "item_type": "goods"})).status_code == 201
    v = (await admin.post("/master/vendors", json={"name": f"Map Vendor {t}", "pan": "ABCDE1234F"})).json()["vendor"]
    r = await admin.post("/master/vendor-items", json={"vendor_code": v["vendor_code"], "item_code": f"I{t}",
                                                       "latest_price": 80000, "lead_time_days": 5})
    assert r.status_code == 201 and r.json()["vendor_item"]["latest_price"] == "80000.00"
    r = await admin.put(f"/master/vendor-items/{v['vendor_code']}/I{t}", json={"status": "inactive"})
    assert r.status_code == 200 and r.json()["vendor_item"]["status"] == "inactive"
    r = await admin.put(f"/master/vendors/{v['vendor_code']}", json={"quote_email": "not-an-email"})
    assert r.status_code == 422 and r.json()["details"]["errors"][0]["field"] == "quote_email"


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["data_admin", "procurement"])
async def test_possible_duplicate_then_create_anyway(api, role):
    client = api(role)
    name = f"Acme Traders {tag()}"
    first = (await client.post("/master/vendors", json={"name": name})).json()["vendor"]
    r = await client.post("/master/vendors", json={"name": f" {name.lower()} "})
    assert r.status_code == 409
    body = r.json()
    assert body["code"] == "possible_duplicate" and body["details"]["vendor_code"] == first["vendor_code"]
    assert body["message"] == f"Vendor {first['vendor_code']} ({name}) already exists."
    r = await client.post("/master/vendors", json={"name": f" {name.lower()} ", "confirm_new": True})
    assert r.status_code == 201 and r.json()["vendor"]["vendor_code"] != first["vendor_code"]
    r = await client.post("/master/vendors", json={"name": name, "confirm_new": "maybe"})
    assert r.status_code == 422                                       # still a checked field
