from contextvars import ContextVar
import uuid

# The "sticky note". "-" means no request is running right now.
_request_id: ContextVar[str] = ContextVar("request_id", default="-")


def new_request_id() -> str:
    """Make a fresh ticket number."""
    return uuid.uuid4().hex


def set_request_id(value: str) -> None:
    """Attach the ticket number to the current request."""
    _request_id.set(value)


def get_request_id() -> str:
    """Read the ticket number of the current request."""
    return _request_id.get()