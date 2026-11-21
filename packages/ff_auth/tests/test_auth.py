import uuid
from datetime import datetime, timedelta, timezone

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

from ff_auth import Auth, AuthError, JwksClient, RoleGrant, UserPrincipal, add_auth_error_handler, scope_hash

ISS, AUD = "financeflow-identity", "financeflow"


def new_key(kid: str):
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
    jwk.update(kid=kid, use="sig", alg="RS256")
    return private, jwk


def token(private, kid, *, roles=None, minutes=15, aud=AUD):
    now = datetime.now(timezone.utc)
    claims = {
        "iss": ISS, "aud": aud, "sub": str(uuid.uuid4()), "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()), "exp": int((now + timedelta(minutes=minutes)).timestamp()),
        "email": "ravi@company.com", "department": "Accounts Payable",
        "roles": roles or [{"role": "employee", "scope": "global"}],
    }
    return jwt.encode(claims, private, algorithm="RS256", headers={"kid": kid})


class FakeIdentity:
    """Nakli Identity: JWKS board jo hum test mein badal sakte hain."""

    def __init__(self, *jwks):
        self.keys, self.down, self.calls = list(jwks), False, 0

    def transport(self):
        def handler(request):
            self.calls += 1
            if self.down:
                return httpx.Response(503)
            return httpx.Response(200, json={"keys": self.keys})
        return httpx.MockTransport(handler)


def make_auth(identity, **jwks_options):
    client = JwksClient("http://identity/.well-known/jwks.json",
                        transport=identity.transport(), **jwks_options)
    return Auth(jwks_url="unused", issuer=ISS, audience=AUD, jwks=client)


def role(key):
    return RoleGrant(key, "global")


@pytest.mark.asyncio
async def test_valid_token_gives_the_user_and_roles():
    private, jwk = new_key("k1")
    user = await make_auth(FakeIdentity(jwk)).verify(token(private, "k1"))
    assert user.email == "ravi@company.com"
    assert user.role_keys == {"employee"}


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", ["expired", "wrong_audience", "unknown_key", "garbage"])
async def test_bad_tokens_are_rejected(bad):
    private, jwk = new_key("k1")
    other, _ = new_key("hacker")
    tokens = {
        "expired": token(private, "k1", minutes=-1),
        "wrong_audience": token(private, "k1", aud="other-app"),
        "unknown_key": token(other, "hacker"),  # design test 7: unknown key rejected
        "garbage": "yeh.token.nahi",
    }
    with pytest.raises(AuthError) as caught:
        await make_auth(FakeIdentity(jwk)).verify(tokens[bad])
    assert caught.value.status == 401


@pytest.mark.asyncio
async def test_rotated_key_still_verifies_old_tokens():
    # Design test 7: rotation ke baad purani key wala token bhi chale
    old_private, old_jwk = new_key("old")
    _, new_jwk = new_key("new")
    user = await make_auth(FakeIdentity(new_jwk, old_jwk)).verify(token(old_private, "old"))
    assert user.role_keys == {"employee"}


@pytest.mark.asyncio
async def test_new_key_is_fetched_when_kid_is_unknown():
    old_private, old_jwk = new_key("old")
    new_private, new_jwk = new_key("new")
    identity = FakeIdentity(old_jwk)
    auth = make_auth(identity, min_refresh_seconds=0)
    await auth.verify(token(old_private, "old"))
    identity.keys = [new_jwk, old_jwk]  # Identity ne nayi key lagayi
    await auth.verify(token(new_private, "new"))
    assert identity.calls == 2


@pytest.mark.asyncio
async def test_identity_down_uses_cached_keys_but_never_fetched_gives_503():
    private, jwk = new_key("k1")
    identity = FakeIdentity(jwk)
    auth = make_auth(identity, min_refresh_seconds=0, cache_seconds=3600)
    await auth.verify(token(private, "k1"))
    identity.down = True
    await auth.verify(token(private, "k1"))  # yaad se chala

    down = FakeIdentity(jwk)
    down.down = True
    with pytest.raises(AuthError) as caught:
        await make_auth(down).verify(token(private, "k1"))  # pehli baar hi Identity band
    assert caught.value.status == 503


def test_scope_hash_ignores_role_order_and_department():
    a = UserPrincipal(uuid.uuid4(), "a@x.com", "Payroll", (role("employee"), role("auditor")), "t")
    b = UserPrincipal(uuid.uuid4(), "b@x.com", "Accounts Payable", (role("auditor"), role("employee")), "t")
    c = UserPrincipal(uuid.uuid4(), "c@x.com", "Payroll", (role("employee"),), "t")
    assert scope_hash(a) == scope_hash(b)  # same roles, alag department: same group
    assert scope_hash(a) != scope_hash(c)


def test_require_role_in_a_real_route():
    private, jwk = new_key("k1")
    auth = make_auth(FakeIdentity(jwk))
    app = FastAPI()
    add_auth_error_handler(app)

    @app.get("/admin-only")
    async def admin_only(user=Depends(auth.require_role("knowledge_admin"))):
        return {"ok": True}

    client = TestClient(app)
    assert client.get("/admin-only").status_code == 401  # token hi nahi
    employee = token(private, "k1")
    r = client.get("/admin-only", headers={"Authorization": f"Bearer {employee}"})
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    admin = token(private, "k1", roles=[{"role": "knowledge_admin", "scope": "global"}])
    assert client.get("/admin-only", headers={"Authorization": f"Bearer {admin}"}).status_code == 200
