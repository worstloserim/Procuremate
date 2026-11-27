"""DB test fixture: every test runs inside one transaction that is rolled back at the end.
Code under test may commit; with create_savepoint that only releases a savepoint."""
import os

# Tests use their own service key, never the real one from the root .env
# (environment variables win over .env files in pydantic-settings). Same as Identity's conftest.
TEST_SERVICE_KEY = "test-internal-service-key"
os.environ["INTERNAL_SERVICE_KEY"] = TEST_SERVICE_KEY

import uuid  # noqa: E402

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.clients.identity import IdentityUnavailable  # noqa: E402
from app.settings import get_settings  # noqa: E402


class FakeIdentity:
    """Stands in for app.clients.identity.IdentityClient. people: {user_id: hierarchy dict}."""

    def __init__(self, people: dict | None = None, down: bool = False) -> None:
        self.people, self.down, self.calls = dict(people or {}), down, []

    def add(self, email: str, *, partner: bool = True, active: bool = True, agent: bool = False,
            reporting_partner: uuid.UUID | None = None, reporting_manager: uuid.UUID | None = None) -> uuid.UUID:
        user_id = uuid.uuid4()
        self.people[user_id] = {"user_id": str(user_id), "full_name": email.split("@")[0].title(),
                                "email": email, "is_active": active, "is_partner": partner,
                                "is_finance_agent": agent,
                                "reporting_partner": self._ref(reporting_partner),
                                "reporting_manager": self._ref(reporting_manager)}
        return user_id

    def _ref(self, user_id: uuid.UUID | None) -> dict | None:
        """{id, full_name, email} like Identity's hierarchy answer."""
        if user_id is None:
            return None
        person = self.people.get(user_id, {"full_name": "Someone", "email": "someone@company.com"})
        return {"id": str(user_id), "full_name": person["full_name"], "email": person["email"]}

    def add_employee(self, email: str, *, reporting_partner: uuid.UUID | None,
                     reporting_manager: uuid.UUID | None = None) -> uuid.UUID:
        return self.add(email, partner=False, reporting_partner=reporting_partner,
                        reporting_manager=reporting_manager)

    def add_agent(self, email: str, *, active: bool = True) -> uuid.UUID:
        return self.add(email, partner=False, active=active, agent=True)

    async def finance_agents(self):
        self.calls.append(("finance_agents",))
        if self.down:
            raise IdentityUnavailable("ConnectError")
        return [{"id": p["user_id"], "full_name": p["full_name"], "email": p["email"]}
                for p in self.people.values() if p["is_active"] and p.get("is_finance_agent")]

    async def hierarchy(self, user_id):
        self.calls.append(("hierarchy", user_id))
        if self.down:
            raise IdentityUnavailable("ConnectError")
        return self.people.get(user_id)

    async def procurement_users(self):
        self.calls.append(("procurement_users",))
        if self.down:
            raise IdentityUnavailable("ConnectError")
        return [{"id": p["user_id"], "full_name": p["full_name"], "email": p["email"]}
                for p in self.people.values() if p["is_active"] and p.get("is_procurement")]

    def add_procurement(self, email: str) -> uuid.UUID:
        user_id = self.add(email, partner=False)
        self.people[user_id]["is_procurement"] = True
        return user_id

    async def partners(self):
        self.calls.append(("partners",))
        if self.down:
            raise IdentityUnavailable("ConnectError")
        return [{"id": p["user_id"], "full_name": p["full_name"], "email": p["email"]}
                for p in self.people.values() if p["is_active"] and p["is_partner"]]


@pytest.fixture
def identity():
    return FakeIdentity()


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine(get_settings().database_url.get_secret_value(), poolclass=NullPool)
    async with engine.connect() as conn:
        outer = await conn.begin()
        s = AsyncSession(bind=conn, join_transaction_mode="create_savepoint", expire_on_commit=False)
        try:
            yield s
        finally:
            await s.close()
            await outer.rollback()
    await engine.dispose()
