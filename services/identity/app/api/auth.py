from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tokens import jwks
from app.db import get_session
from app.services import auth_service

router = APIRouter(tags=["auth"])


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=256)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=20, max_length=200)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    expires_in: int


def _tokens(pair, response: Response) -> TokenResponse:
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(
        access_token=pair.access_token, refresh_token=pair.refresh_token, expires_in=pair.expires_in
    )


@router.post("/auth/login", response_model=TokenResponse)
async def login(
    body: LoginRequest, response: Response, session: AsyncSession = Depends(get_session)
) -> TokenResponse:
    return _tokens(await auth_service.login(session, body.email, body.password), response)


@router.post("/auth/refresh", response_model=TokenResponse)
async def refresh(
    body: RefreshRequest, response: Response, session: AsyncSession = Depends(get_session)
) -> TokenResponse:
    return _tokens(await auth_service.refresh(session, body.refresh_token), response)


@router.post("/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: RefreshRequest, session: AsyncSession = Depends(get_session)) -> Response:
    await auth_service.logout(session, body.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/.well-known/jwks.json")
async def get_jwks(response: Response) -> dict:
    response.headers["Cache-Control"] = "public, max-age=3600"
    return jwks()