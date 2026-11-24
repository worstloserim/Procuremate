import uuid

from fastapi import APIRouter, Depends
from ff_auth import UserPrincipal
from ff_observability.request_id import get_request_id
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app import usage
from app.core.auth import auth
from app.db import get_session
from app.services import citation_service, search_service
from app.settings import get_settings

router = APIRouter(tags=["search"])


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    k: int = Field(default=10, ge=1, le=50)


class CitationRef(BaseModel):
    document_id: uuid.UUID
    version_id: uuid.UUID


@router.post("/search")
async def search(
    body: SearchRequest,
    user: UserPrincipal = Depends(auth.current_user),  # roles only from the verified token
    session: AsyncSession = Depends(get_session),
) -> dict:
    # usage context: the query embedding gets an llm_usage row (written in its own session)
    async with usage.context(user.user_id, usage.role_group(user), get_request_id()):
        chunks = await search_service.search(
            session, body.query, sorted(user.role_keys), body.k,
            get_settings().search_candidates_per_leg,
        )
    return {"chunks": [c.model_dump(mode="json") for c in chunks]}


@router.post("/citations/validate")
async def validate_citations(
    body: list[CitationRef],
    user: UserPrincipal = Depends(auth.current_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    invalid = await citation_service.validate(
        session, [(c.document_id, c.version_id) for c in body[:50]], sorted(user.role_keys)
    )
    return {
        "valid": not invalid,
        "invalid": [
            {"document_id": str(d), "version_id": str(v), "reason": r} for d, v, r in invalid
        ],
    }
