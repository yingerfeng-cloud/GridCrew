"""Async PostgreSQL engine and health probe."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from math import isfinite
from threading import Lock
from time import perf_counter
from typing import Any

from gridcrew_config import Settings
from sqlalchemy import event, text
from sqlalchemy.engine import Connection, Engine, ExceptionContext, ExecutionContext
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

SqlExecutionObserver = Callable[[float, bool], None]
_SQL_STARTED = "_gridcrew_sql_started"
_SQL_INSTALLED = "_gridcrew_sql_observer_installed"
_SQL_INSTALL_LOCK = Lock()


def create_database_engine(
    settings: Settings, *, observer: SqlExecutionObserver | None = None
) -> AsyncEngine:
    engine = create_async_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
    )
    if observer is not None:
        _install_sql_observer(engine.sync_engine, observer)
    return engine


def _install_sql_observer(engine: Engine, observer: SqlExecutionObserver) -> None:
    """Observe cursor execution only; no SQL, parameters or exceptions leave this adapter.

    A fresh execution context owns its single timer. Pop it before reporting so
    success/error paths cannot double-count or retain state after a callback fails.
    Listeners belong to this engine and never require a process-wide context map.
    """

    def before(
        connection: Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: ExecutionContext,
        executemany: bool,
    ) -> None:
        try:
            context.__dict__.pop(_SQL_STARTED, None)
            context.__dict__[_SQL_STARTED] = perf_counter()
        except BaseException:
            # Observation is optional, including a broken clock/adapter.
            return

    def complete(context: ExecutionContext | None, failed: bool) -> None:
        try:
            if context is None:
                return  # Connection failures are not cursor SQL executions.
            started = context.__dict__.pop(_SQL_STARTED, None)
            if not isinstance(started, float):
                return
            duration = max(0.0, perf_counter() - started)
            if isfinite(duration):
                observer(duration, failed)
        except BaseException:
            # Never replace the actual SQL result, exception or cancellation.
            return

    def after(
        connection: Connection,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: ExecutionContext,
        executemany: bool,
    ) -> None:
        complete(context, False)

    def error(context: ExceptionContext) -> None:
        complete(context.execution_context, True)

    listeners: tuple[tuple[str, Callable[..., None]], ...] = (
        ("before_cursor_execute", before),
        ("after_cursor_execute", after),
        ("handle_error", error),
    )
    with _SQL_INSTALL_LOCK:
        if engine.__dict__.get(_SQL_INSTALLED):
            return
        installed: list[tuple[str, Callable[..., None]]] = []
        try:
            for name, listener in listeners:
                event.listen(engine, name, listener)
                installed.append((name, listener))
            engine.__dict__[_SQL_INSTALLED] = True
        except BaseException:
            for name, listener in reversed(installed):
                with suppress(BaseException):
                    event.remove(engine, name, listener)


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
