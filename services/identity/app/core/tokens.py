"""Access token (JWT, RS256) banana. Check karna ff_auth package ka kaam hai."""
import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, RSAPublicKey
from jwt.algorithms import RSAAlgorithm

from app.settings import get_settings

ALGORITHM = "RS256"


@dataclass(frozen=True)
class SigningKey:
    private_key: RSAPrivateKey
    kid: str


# ---------- kid nikaalna ----------

def public_key_id(public_key: RSAPublicKey) -> str:
    """Public key ka SHA-256, pehle 16 akshar. Ek key ka kid hamesha same."""
    public_der = public_key.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return hashlib.sha256(public_der).hexdigest()[:16]


def key_id(private_key: RSAPrivateKey) -> str:
    return public_key_id(private_key.public_key())


# ---------- asli mohar (private key) padhna ----------   ← yeh do functions hat gaye the

def load_signing_key(path: Path) -> SigningKey:
    private_key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(private_key, RSAPrivateKey):
        raise ValueError(f"{path} RSA private key nahi hai")
    return SigningKey(private_key=private_key, kid=key_id(private_key))


@lru_cache
def signing_key() -> SigningKey:
    """Key file ek hi baar padho, phir yaad rakho."""
    return load_signing_key(get_settings().jwt_private_key_path)


# ---------- token banana ----------

def create_access_token(
    *,
    user_id: uuid.UUID,
    email: str,
    department: str | None,
    roles: list[dict[str, str]],
    now: datetime | None = None,
    key: SigningKey | None = None,
) -> str:
    """Design ke claims ke saath 15 minute ka signed token."""
    settings = get_settings()
    key = key or signing_key()
    now = now or datetime.now(timezone.utc)
    claims = {
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "sub": str(user_id),
        "jti": str(uuid.uuid4()),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.access_token_minutes)).timestamp()),
        "email": email,
        "department": department,
        "roles": roles,
    }
    return jwt.encode(claims, key.private_key, algorithm=ALGORITHM, headers={"kid": key.kid})


# ---------- notice board (JWKS): mohar ka namoona ----------

def load_public_key(path: Path) -> RSAPublicKey:
    public_key = serialization.load_pem_public_key(path.read_bytes())
    if not isinstance(public_key, RSAPublicKey):
        raise ValueError(f"{path} RSA public key nahi hai")
    return public_key


def public_jwk(public_key: RSAPublicKey) -> dict:
    """Ek public key ko JWK (JSON) mein badlo. Sirf n aur e, private kuch nahi."""
    jwk = RSAAlgorithm.to_jwk(public_key, as_dict=True)
    jwk.pop("key_ops", None)  # standard: 'use' aur 'key_ops' saath nahi; hum 'use' rakhte hain
    jwk.update({"kid": public_key_id(public_key), "use": "sig", "alg": ALGORITHM})
    return jwk


@lru_cache
def jwks() -> dict:
    """Current key pehle, phir purani keys (rotation ke liye)."""
    current = signing_key().private_key.public_key()
    previous = [load_public_key(p) for p in get_settings().jwt_previous_public_key_paths]
    return {"keys": [public_jwk(key) for key in [current, *previous]]}