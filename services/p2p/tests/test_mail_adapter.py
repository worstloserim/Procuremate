import pytest

from app.core.wiring import build_mail_adapter
from app.mail.adapter import GraphMailAdapter, SimulatorMailAdapter


def test_simulator_keeps_messages_in_memory():
    mail = build_mail_adapter("simulator")
    assert isinstance(mail, SimulatorMailAdapter)
    sent = mail.send(["vendor@example.com"], "RT0000001 RFQ", "Please quote", cc=["agent@example.com"])
    assert mail.inbox() == [sent]
    assert sent.cc == ("agent@example.com",) and sent.message_id


def test_graph_is_not_built_yet():
    mail = build_mail_adapter("graph")
    assert isinstance(mail, GraphMailAdapter)
    with pytest.raises(NotImplementedError):
        mail.send(["a@example.com"], "s", "b")
    with pytest.raises(NotImplementedError):
        mail.inbox()


def test_unknown_mode():
    with pytest.raises(ValueError):
        build_mail_adapter("smtp")
