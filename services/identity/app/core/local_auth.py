"""Identity checks its own tokens with its own public keys (no HTTP call to itself)."""
import jwt
from ff_auth import Auth, UnknownKey

from app.core.tokens import jwks
from app.settings import get_settings


class LocalKeys:
    async def get_key(self, kid: str):
        for key in jwks()["keys"]:
            if key["kid"] == kid:
                return jwt.PyJWK(key).key
        raise UnknownKey()


_settings = get_settings()
auth = Auth(jwks_url="local", issuer=_settings.jwt_issuer, audience=_settings.jwt_audience, jwks=LocalKeys())
