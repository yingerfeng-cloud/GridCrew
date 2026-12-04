"""Passive cursor timing with real SQLite/SQLAlchemy, never an external database."""

from __future__ import annotations

import asyncio
import gc
import math
import sqlite3
import weakref
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest
from gridcrew_config import Settings
from gridcrew_persistence import database
from pydantic import SecretStr
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, ExceptionContext, ExecutionContext
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import QueuePool


@pytest.fixture
def engine() -> Iterator[Engine]:
    value = create_engine("sqlite://")
    try:
        yield value
    finally:
        value.dispose()


def test_real_sql_success_error_and_canary_never_cross_observer(engine: Engine) -> None:
    reports: list[tuple[float, bool]] = []
    contexts: list[ExecutionContext] = []
    actual_errors: list[BaseException | None] = []
    database._install_sql_observer(
        engine, lambda duration, failed: reports.append((duration, failed))
    )

    def capture_context(*args: Any) -> None:
        contexts.append(args[4])

    def capture_error(context: ExceptionContext) -> None:
        assert context.execution_context is not None
        contexts.append(context.execution_context)
        actual_errors.append(context.sqlalchemy_exception)

    event.listen(engine, "before_cursor_execute", capture_context)
    event.listen(engine, "handle_error", capture_error)
    marker = "synthetic-sql-private-parameter-canary"
    with engine.connect() as connection:
        assert (
            connection.scalar(
                text("SELECT :value /* statement-private-canary */"), {"value": marker}
            )
            == marker
        )
        with pytest.raises(OperationalError) as caught:
            connection.exec_driver_sql("SELECT * FROM missing_private_canary_table")
    assert len(reports) == 2 and [failed for _, failed in reports] == [False, True]
    assert all(
        type(duration) is float and math.isfinite(duration) and duration >= 0
        for duration, _ in reports
    )
    assert actual_errors == [caught.value] and actual_errors[0] is caught.value
    assert all(database._SQL_STARTED not in context.__dict__ for context in contexts)
    assert marker not in repr(reports) and "private" not in repr(reports)


@pytest.mark.parametrize(
    "failure", [RuntimeError, asyncio.CancelledError, KeyboardInterrupt, SystemExit]
)
def test_observer_failure_never_replaces_success_or_original_sql_error(
    engine: Engine, failure: type[BaseException]
) -> None:
    calls = 0

    def broken(duration: float, failed: bool) -> None:
        nonlocal calls
        calls += 1
        raise failure("synthetic observer private canary")

    database._install_sql_observer(engine, broken)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT 7")) == 7
        with pytest.raises(OperationalError):
            connection.exec_driver_sql("SELECT * FROM missing_private_canary_table")
        # The failed context did not contaminate the next successful execution.
        assert connection.scalar(text("SELECT 9")) == 9
    assert calls == 3


def test_original_business_cancellation_is_preserved(engine: Engine) -> None:
    reports: list[tuple[float, bool]] = []
    cancellation = asyncio.CancelledError("synthetic private cancellation")
    database._install_sql_observer(
        engine, lambda duration, failed: reports.append((duration, failed))
    )

    def cancel(*args: Any) -> None:
        raise cancellation

    event.listen(engine, "do_execute", cancel)
    with pytest.raises(asyncio.CancelledError) as caught, engine.connect() as connection:
        connection.exec_driver_sql("SELECT 7")
    assert caught.value is cancellation
    assert len(reports) == 1 and reports[0][1] is True


def test_transactions_and_sql_count_are_unchanged(engine: Engine) -> None:
    reports: list[tuple[float, bool]] = []
    database._install_sql_observer(
        engine, lambda duration, failed: reports.append((duration, failed))
    )
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE observation_test (value INTEGER)")
    with engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(
            text("INSERT INTO observation_test (value) VALUES (:value)"), {"value": 7}
        )
        transaction.rollback()
        assert connection.scalar(text("SELECT COUNT(*) FROM observation_test")) == 0
    assert len(reports) == 3 and all(not failed for _, failed in reports)


def test_factory_is_default_off_and_same_engine_is_never_listened_twice(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    wrapped = cast(AsyncEngine, SimpleNamespace(sync_engine=engine))
    factory = Mock(return_value=wrapped)
    monkeypatch.setattr(database, "create_async_engine", factory)
    settings = Settings(
        database_url=SecretStr("postgresql+asyncpg://gridcrew:canary@localhost/gridcrew"),
        s3_access_key=SecretStr("access"),
        s3_secret_key=SecretStr("secret"),
    )
    assert database.create_database_engine(settings) is wrapped
    assert not engine.__dict__.get(database._SQL_INSTALLED)
    assert not tuple(engine.dispatch.before_cursor_execute)
    first, second = Mock(), Mock()
    assert database.create_database_engine(settings, observer=first) is wrapped
    assert database.create_database_engine(settings, observer=second) is wrapped
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT 1")) == 1
    assert first.call_count == 1 and second.call_count == 0
    assert len(tuple(engine.dispatch.before_cursor_execute)) == 1
    assert len(tuple(engine.dispatch.after_cursor_execute)) == 1
    assert factory.call_args.kwargs == {"pool_pre_ping": True, "pool_size": 5, "max_overflow": 5}


def test_connect_failure_is_not_invented_as_a_sql_execution() -> None:
    original = sqlite3.OperationalError("synthetic connect private canary")

    def fail() -> Any:
        raise original

    value = create_engine("sqlite://", creator=fail)
    observer = Mock()
    contexts: list[ExecutionContext | None] = []
    database._install_sql_observer(value, observer)

    def capture_error(context: ExceptionContext) -> None:
        contexts.append(context.execution_context)

    event.listen(value, "handle_error", capture_error)
    try:
        with pytest.raises(OperationalError) as caught:
            value.connect()
        assert caught.value.orig is original and contexts == [None]
        observer.assert_not_called()
    finally:
        value.dispose()


def test_installation_failure_removes_partial_listeners_and_keeps_engine_usable(
    engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    listen = event.listen

    def fail_after_first(target: Any, name: str, callback: Any) -> None:
        if name == "after_cursor_execute":
            raise RuntimeError("synthetic installation failure")
        listen(target, name, callback)

    observer = Mock()
    with monkeypatch.context() as local:
        local.setattr(event, "listen", fail_after_first)
        database._install_sql_observer(engine, observer)
    assert not tuple(engine.dispatch.before_cursor_execute)
    assert not engine.__dict__.get(database._SQL_INSTALLED)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT 1")) == 1
    observer.assert_not_called()
    database._install_sql_observer(engine, observer)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT 2")) == 2
    assert observer.call_count == 1


def test_concurrent_connections_and_installers_do_not_share_timers() -> None:
    value = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=QueuePool,
        pool_size=4,
        max_overflow=0,
    )
    reports: list[tuple[float, bool]] = []
    contexts: list[ExecutionContext] = []
    lock, barrier = Lock(), Barrier(4)

    def report(duration: float, failed: bool) -> None:
        with lock:
            reports.append((duration, failed))

    def context(*args: Any) -> None:
        with lock:
            contexts.append(args[4])

    def run(number: int) -> None:
        database._install_sql_observer(value, report)
        with value.connect() as connection:
            barrier.wait(timeout=5)
            for _ in range(10):
                assert connection.scalar(text("SELECT :value"), {"value": number}) == number

    event.listen(value, "before_cursor_execute", context)
    try:
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(run, range(4)))
        assert len(reports) == 40 and all(not failed for _, failed in reports)
        assert all(math.isfinite(duration) and duration >= 0 for duration, _ in reports)
        assert len(contexts) == 40 and len({id(item) for item in contexts}) == 40
        assert all(database._SQL_STARTED not in item.__dict__ for item in contexts)
        assert len(tuple(value.dispatch.before_cursor_execute)) == 2
    finally:
        value.dispose()


def test_disposed_engine_and_its_observer_are_not_retained_globally() -> None:
    def own_engine() -> tuple[weakref.ReferenceType[Engine], weakref.ReferenceType[Any]]:
        value, observer = create_engine("sqlite://"), Mock()
        database._install_sql_observer(value, observer)
        with value.connect() as connection:
            assert connection.scalar(text("SELECT 1")) == 1
        value.dispose()
        return weakref.ref(value), weakref.ref(observer)

    engine_ref, observer_ref = own_engine()
    gc.collect()
    assert engine_ref() is None and observer_ref() is None
