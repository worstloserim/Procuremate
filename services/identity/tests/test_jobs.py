import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.jobs import purge_refresh_tokens
from app.models import RefreshToken, User


@pytest.mark.asyncio
async def test_old_refresh_tokens_are_purged_and_fresh_ones_kept(session):
    user = User(full_name="Job Test", email="job.test@company.com")
    session.add(user)
    await session.flush()
    now = datetime.now(timezone.utc)
    old = RefreshToken(user_id=user.id, family_id=uuid.uuid4(), token_hash="old-" + uuid.uuid4().hex,
                       expires_at=now - timedelta(days=20))
    fresh = RefreshToken(user_id=user.id, family_id=uuid.uuid4(), token_hash="new-" + uuid.uuid4().hex,
                         expires_at=now + timedelta(days=7))
    session.add_all([old, fresh])
    await session.flush()

    assert await purge_refresh_tokens(session, now) >= 1
    left = (await session.scalars(select(RefreshToken.token_hash).where(RefreshToken.user_id == user.id))).all()
    assert left == [fresh.token_hash]
