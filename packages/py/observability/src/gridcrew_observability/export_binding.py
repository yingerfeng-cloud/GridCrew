"""Trusted process-scoped OTLP destination; no client fields or ambient credentials."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class LocalOtlpBinding:
    endpoint: str
    token: str = field(repr=False)


_binding: ContextVar[LocalOtlpBinding | None] = ContextVar("gridcrew_local_otlp", default=None)


@contextmanager
def bind_local_otlp(value: LocalOtlpBinding) -> Iterator[None]:
    if _binding.get() is not None:
        raise ValueError("A local telemetry destination is already bound")
    original = _binding.set(value)
    try:
        yield
    finally:
        _binding.reset(original)


def local_otlp_binding() -> LocalOtlpBinding | None:
    return _binding.get()
