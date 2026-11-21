import base64
import json
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core.tokens import SigningKey, create_access_token, key_id, signing_key
from app.settings import get_settings

SETTINGS = get_settings()
REAL_KEY = signing_key()
PUBLIC_KEY = REAL_KEY.private_key.public_key()
ROLES = [{"role": "employee", "scope": "global"}]


def make_token(**overrides) -> str:
    args = dict(
        user_id=uuid.uuid4(), email="ravi@company.com", department="Accounts Payable", roles=ROLES
    )
    args.update(overrides)
    return create_access_token(**args)


def verify(token: str, audience: str | None = None) -> dict:
    """Wahi check jo ff_auth har service mein karega."""
    return jwt.decode(
        token,
        PUBLIC_KEY,
        algorithms=["RS256"],  # sirf RS256 maano, token jo bhi kahe
        audience=audience or SETTINGS.jwt_audience,
        issuer=SETTINGS.jwt_issuer,
    )


def test_token_has_the_design_claims():
    user_id = uuid.uuid4()
    token = make_token(user_id=user_id)
    claims = verify(token)
    header = jwt.get_unverified_header(token)

    assert header["alg"] == "RS256"
    assert header["kid"] == REAL_KEY.kid
    assert claims["sub"] == str(user_id)
    assert claims["email"] == "ravi@company.com"
    assert claims["department"] == "Accounts Payable"
    assert claims["roles"] == ROLES
    assert claims["exp"] - claims["iat"] == 15 * 60  # 15 minute
    assert claims["jti"]


def test_every_token_gets_its_own_jti():
    assert verify(make_token())["jti"] != verify(make_token())["jti"]


def test_changed_roles_break_the_signature():
    # Hamla: payload mein employee ko finance_admin bana do, signature wahi rakho
    header, payload, signature = make_token().split(".")
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    data["roles"] = [{"role": "finance_admin", "scope": "global"}]
    forged_payload = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    forged = ".".join([header, forged_payload, signature])

    with pytest.raises(jwt.InvalidSignatureError):
        verify(forged)


def test_token_signed_by_another_key_is_rejected():
    # Hamla: apni key bana ke token sign karo
    fake_private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    fake_key = SigningKey(private_key=fake_private, kid=key_id(fake_private))
    with pytest.raises(jwt.InvalidSignatureError):
        verify(make_token(key=fake_key))


def test_expired_token_is_rejected():
    seventeen_minutes_ago = datetime.now(timezone.utc) - timedelta(minutes=17)
    with pytest.raises(jwt.ExpiredSignatureError):
        verify(make_token(now=seventeen_minutes_ago))


def test_token_for_another_app_is_rejected():
    with pytest.raises(jwt.InvalidAudienceError):
        verify(make_token(), audience="some-other-app")