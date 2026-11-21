import uuid

import jwt

from app.core.tokens import create_access_token, signing_key
from app.settings import get_settings


def test_jwks_lists_the_current_key(client):
    response = client.get("/.well-known/jwks.json")
    assert response.status_code == 200
    first = response.json()["keys"][0]
    assert first["kid"] == signing_key().kid
    assert first["kty"] == "RSA"
    assert first["alg"] == "RS256"
    assert first["use"] == "sig"


def test_jwks_never_contains_private_key_parts(client):
    for key in client.get("/.well-known/jwks.json").json()["keys"]:
        # RSA private key ke hisse. Inme se ek bhi gaya toh koi bhi tokens bana sakta hai.
        assert not {"d", "p", "q", "dp", "dq", "qi"} & key.keys()


def test_jwks_can_be_cached_for_an_hour(client):
    response = client.get("/.well-known/jwks.json")
    assert response.headers["cache-control"] == "public, max-age=3600"


def test_another_service_can_verify_a_token_using_only_jwks(client):
    # Jaise Chat service karegi: sirf JWKS se key lo, aur token check karo.
    token = create_access_token(
        user_id=uuid.uuid4(), email="ravi@company.com", department=None,
        roles=[{"role": "employee", "scope": "global"}],
    )
    kid = jwt.get_unverified_header(token)["kid"]
    keys = {k["kid"]: k for k in client.get("/.well-known/jwks.json").json()["keys"]}
    public_key = jwt.PyJWK(keys[kid]).key

    settings = get_settings()
    claims = jwt.decode(
        token, public_key, algorithms=["RS256"],
        audience=settings.jwt_audience, issuer=settings.jwt_issuer,
    )
    assert claims["email"] == "ravi@company.com"