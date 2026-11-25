"""Mail adapter (P1.6, owner decision Q3): the simulator writes email_messages rows in the caller's transaction."""
import uuid

import pytest
from sqlalchemy import select

from app.core.wiring import build_mail_adapter
from app.mail.adapter import GraphMailAdapter, SimulatorMailAdapter
from app.models import EmailMessage


@pytest.mark.asyncio
async def test_simulator_writes_a_row_in_the_same_transaction(session):
    mail = build_mail_adapter("simulator")
    assert isinstance(mail, SimulatorMailAdapter) and mail.mode == "simulator"
    who = uuid.uuid4()
    sent = await mail.send(session, kind="test", to=["vendor@example.com"], subject="RT0000001 RFQ",
                           body="Please quote", cc=["agent@example.com"], to_user_ids=[who])
    row = await session.scalar(select(EmailMessage).where(EmailMessage.message_id == sent.message_id))
    assert row is sent and row.status == "sent" and row.sent_at is not None and row.direction == "out"
    assert row.to_addresses == ["vendor@example.com"] and row.cc_addresses == ["agent@example.com"]
    assert row.to_user_ids == [who] and row.mail_mode == "simulator"
    assert sent.message_id in [m.message_id for m in await mail.inbox(session, 50)]


@pytest.mark.asyncio
async def test_graph_is_not_built_yet(session):
    mail = build_mail_adapter("graph")
    assert isinstance(mail, GraphMailAdapter)
    with pytest.raises(NotImplementedError):
        await mail.send(session, kind="x", to=["a@example.com"], subject="s", body="b")
    with pytest.raises(NotImplementedError):
        await mail.inbox(session)


def test_unknown_mode():
    with pytest.raises(ValueError):
        build_mail_adapter("smtp")
