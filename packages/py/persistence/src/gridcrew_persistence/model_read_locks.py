"""Session-local shared row locks while rechecking an exact existing decision.

Readers can overlap, while ordinary sends/receipts keep their exclusive locks.
The scope never changes authorization or permits recording a new decision.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy.ext.asyncio import AsyncSession

_reader: ContextVar[AsyncSession | None] = ContextVar("model_read_lock_session", default=None)


@contextmanager
def model_read_locks(session: AsyncSession, *, enabled: bool) -> Iterator[None]:
    token = _reader.set(session if enabled else None)
    try:
        yield
    finally:
        _reader.reset(token)


def shared_model_read_lock(session: AsyncSession) -> bool:
    return _reader.get() is session
