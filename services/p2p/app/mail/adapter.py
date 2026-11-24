"""One interface for sending and reading P2P email; the mode is chosen in app/core/wiring.py.

- SimulatorMailAdapter (MAIL_MODE=simulator): for local demos.
  NOTE: today it keeps messages IN MEMORY, so each process (the API and the P2P worker) has its own
  inbox and everything is lost on restart. Batch P2 moves it to the email_messages table, because
  the API and the worker are separate processes and must see the same mail. That table is not created yet.
- GraphMailAdapter (MAIL_MODE=graph): the shared Outlook mailbox through Microsoft Graph. Not built yet.
"""
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass(frozen=True)
class MailMessage:
    to: tuple[str, ...]
    subject: str
    body: str
    cc: tuple[str, ...] = ()
    message_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    sent_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class MailAdapter(ABC):
    @abstractmethod
    def send(self, to: list[str], subject: str, body: str, cc: list[str] | None = None) -> MailMessage: ...

    @abstractmethod
    def inbox(self) -> list[MailMessage]: ...


class SimulatorMailAdapter(MailAdapter):
    def __init__(self) -> None:
        self._messages: list[MailMessage] = []

    def send(self, to, subject, body, cc=None) -> MailMessage:
        message = MailMessage(to=tuple(to), subject=subject, body=body, cc=tuple(cc or ()))
        self._messages.append(message)
        return message

    def inbox(self) -> list[MailMessage]:
        return list(self._messages)


class GraphMailAdapter(MailAdapter):
    def send(self, to, subject, body, cc=None) -> MailMessage:
        raise NotImplementedError("MAIL_MODE=graph (Microsoft Graph) is not built yet; use MAIL_MODE=simulator")

    def inbox(self) -> list[MailMessage]:
        raise NotImplementedError("MAIL_MODE=graph (Microsoft Graph) is not built yet; use MAIL_MODE=simulator")
