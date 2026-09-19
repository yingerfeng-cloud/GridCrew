"""Async PostgreSQL engine and health probe."""

from __future__ import annotations

from dataclasses import dataclass
from time import perf_counter

from gridcrew_config import Settings
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def create_database_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
    )


@dataclass(frozen=True, slots=True)
class ProbeResult:
    available: bool
    latency_ms: float
    message: str | None = None


class DatabaseProbe:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def check(self) -> ProbeResult:
        started = perf_counter()
        try:
            async with self._engine.connect() as connection:
                value = await connection.scalar(text("SELECT 1"))
            if value != 1:
                return ProbeResult(False, _elapsed_ms(started), "unexpected probe result")
        except Exception:  # The API maps adapter failure to a non-sensitive status.
            return ProbeResult(False, _elapsed_ms(started), "connection failed")
        return ProbeResult(True, _elapsed_ms(started))


def _elapsed_ms(started: float) -> float:
    return round((perf_counter() - started) * 1000, 3)
