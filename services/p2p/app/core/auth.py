"""One Auth object for the whole service (ff_auth checks tokens with Identity's JWKS: RS256, exp, iss, aud)."""
from ff_auth import Auth

from app.settings import get_settings

_settings = get_settings()
auth = Auth(
    jwks_url=_settings.identity_jwks_url,
    issuer=_settings.jwt_issuer,
    audience=_settings.jwt_audience,
)
