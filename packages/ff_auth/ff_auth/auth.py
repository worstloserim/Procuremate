"""FastAPI ke liye: current_user aur require_role."""
import uuid

import jwt
from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from ff_observability.request_id import get_request_id

from ff_auth.jwks import JwksClient, KeysUnavailable, UnknownKey
from ff_auth.principal import RoleGrant, UserPrincipal


class AuthError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.status, self.code, self.message = status, code, message


def _not_signed_in() -> AuthError:
    return AuthError(401, "not_authenticated", "Please sign in again.")


class Auth:
    def __init__(
        self, *, jwks_url: str, issuer: str, audience: str, jwks: JwksClient | None = None
    ) -> None:
        self.issuer = issuer
        self.audience = audience
        self.jwks = jwks or JwksClient(jwks_url)

    async def verify(self, token: str) -> UserPrincipal:
        try:
            kid = jwt.get_unverified_header(token).get("kid")
        except jwt.InvalidTokenError:
            raise _not_signed_in()
        if not kid:
            raise _not_signed_in()
        try:
            key = await self.jwks.get_key(kid)
        except UnknownKey:
            raise _not_signed_in()
        except KeysUnavailable:
            raise AuthError(503, "service_unavailable", "Sign-in check is temporarily unavailable.")
        try:
            claims = jwt.decode(
                token, key,
                algorithms=["RS256"],  # sirf RS256, token jo bhi kahe
                audience=self.audience, issuer=self.issuer,
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
            )
        except jwt.InvalidTokenError:
            raise _not_signed_in()
        return UserPrincipal(
            user_id=uuid.UUID(claims["sub"]),
            email=claims.get("email", ""),
            department=claims.get("department"),
            roles=tuple(RoleGrant(r["role"], r.get("scope", "global")) for r in claims.get("roles", [])),
            token=token,
        )

    async def current_user(self, authorization: str | None = Header(default=None)) -> UserPrincipal:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise _not_signed_in()
        return await self.verify(authorization.split(" ", 1)[1].strip())

    def require_role(self, *roles: str):
        async def dependency(user: UserPrincipal = Depends(self.current_user)) -> UserPrincipal:
            if not user.has_any_role(*roles):
                raise AuthError(403, "forbidden", "You do not have access to this.")
            return user
        return dependency


def add_auth_error_handler(app: FastAPI) -> None:
    @app.exception_handler(AuthError)
    async def auth_error(request: Request, exc: AuthError) -> JSONResponse:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else None
        return JSONResponse(
            status_code=exc.status,
            content={"code": exc.code, "message": exc.message, "request_id": get_request_id()},
            headers=headers,
        )
