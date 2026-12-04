"""Short-lived reuse of pure byte derivations, never facts or execution authority."""

from collections import OrderedDict
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import RLock

MAX_ENTRIES = 16
MAX_RETAINED_BYTES = 2 * 1024 * 1024
MAX_ENTRY_BYTES = 262144


class _ReadDerivations:
    def __init__(self) -> None:
        self.active = True
        self.rows: OrderedDict[tuple[str, tuple[bytes, ...]], bytes] = OrderedDict()
        self.retained = 0
        self.guard = RLock()

    def close(self) -> None:
        with self.guard:
            self.active = False
            self.rows.clear()
            self.retained = 0

    def derive(self, name: str, parts: tuple[bytes, ...], build: Callable[[], bytes]) -> bytes:
        key = name, parts
        key_bytes = len(name.encode()) + sum(len(part) for part in parts)
        if key_bytes > MAX_ENTRY_BYTES:
            return build()
        with self.guard:
            if self.active and key in self.rows:
                self.rows.move_to_end(key)
                return self.rows[key]
        value = build()
        if type(value) is not bytes:
            raise TypeError("Pure read derivations require immutable bytes")
        size = key_bytes + len(value)
        with self.guard:
            # An inherited context cannot repopulate an already-ended Activity.
            if not self.active or size > MAX_ENTRY_BYTES:
                return value
            previous = self.rows.pop(key, None)
            if previous is not None:
                self.retained -= key_bytes + len(previous)
            while self.rows and (
                len(self.rows) >= MAX_ENTRIES or self.retained + size > MAX_RETAINED_BYTES
            ):
                old_key, old_value = self.rows.popitem(last=False)
                self.retained -= (
                    len(old_key[0].encode()) + sum(map(len, old_key[1])) + len(old_value)
                )
            self.rows[key] = value
            self.retained += size
        return value


_current: ContextVar[_ReadDerivations | None] = ContextVar(
    "gridcrew_pure_read_derivations", default=None
)


def read_derivations_active() -> bool:
    memo = _current.get()
    return memo is not None and memo.active


@contextmanager
def activity_read_derivations() -> Iterator[None]:
    """Create one independent scope; clear even on cancellation or a failed effect."""
    memo = _ReadDerivations()
    token = _current.set(memo)
    try:
        yield
    finally:
        memo.close()
        _current.reset(token)


def derive_read_bytes(name: str, parts: tuple[bytes, ...], build: Callable[[], bytes]) -> bytes:
    """Only explicitly selected pure codecs may call this; no I/O/check result reuse."""
    memo = _current.get()
    return build() if memo is None or not memo.active else memo.derive(name, parts, build)
