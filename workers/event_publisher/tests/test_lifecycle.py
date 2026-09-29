"""Publisher cleanup/drain units; not actual delivery/Inbox or OS-signal proof."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from gridcrew_application import DeliveryRunResult, OutboxBacklog
from gridcrew_config import Environment, Settings
from gridcrew_event_publisher import main
from gridcrew_persistence import SqlOutboxDeliveryStore
from pydantic import SecretStr


def _settings() -> Settings:
    return Settings(
        env=Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://unit/unit"),
        s3_access_key=SecretStr("unit"),
        s3_secret_key=SecretStr("unit"),
    )


@pytest.mark.parametrize("phase", ["engine", "store", "service"])
async def test_publisher_setup_failure_disposes_all_created_resources(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    telemetry = Mock()
    engine = Mock(dispose=AsyncMock())
    failure = RuntimeError("unit setup failure")
    monkeypatch.setattr(main, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(
        main,
        "create_database_engine",
        Mock(
            return_value=engine,
            side_effect=failure if phase == "engine" else None,
        ),
    )
    monkeypatch.setattr(
        SqlOutboxDeliveryStore,
        "from_engine",
        Mock(
            side_effect=failure if phase == "store" else None,
        ),
    )
    monkeypatch.setattr(
        main,
        "EventDeliveryService",
        Mock(
            side_effect=failure if phase == "service" else None,
        ),
    )
    with pytest.raises(RuntimeError) as raised:
        await main.run_publisher(_settings())
    assert raised.value is failure
    telemetry.shutdown.assert_called_once()
    assert engine.dispose.await_count == int(phase != "engine")


async def test_stop_waits_current_batch_without_claiming_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    telemetry = MagicMock()
    engine = Mock(dispose=AsyncMock())
    stop, started, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def batch(worker_id: str) -> DeliveryRunResult:
        started.set()
        await release.wait()
        return DeliveryRunResult(claimed=1, delivered=1, retried=0, quarantined=0)

    service = Mock(run_once=AsyncMock(side_effect=batch))
    store = Mock(backlog=AsyncMock(return_value=OutboxBacklog(0, 0, 0)))
    monkeypatch.setattr(main, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(main, "create_database_engine", lambda _: engine)
    monkeypatch.setattr(SqlOutboxDeliveryStore, "from_engine", lambda _: store)
    monkeypatch.setattr(main, "EventDeliveryService", lambda *_args, **_kwargs: service)
    running = asyncio.create_task(main.run_publisher(_settings(), stop=stop))
    try:
        await asyncio.wait_for(started.wait(), 1)
        stop.set()
        await asyncio.sleep(0)
        assert not running.done()
        engine.dispose.assert_not_awaited()
    finally:
        stop.set()
        release.set()
        await asyncio.wait_for(running, 1)
    service.run_once.assert_awaited_once()
    store.backlog.assert_awaited_once()
    engine.dispose.assert_awaited_once()
    telemetry.shutdown.assert_called_once()


async def test_publisher_cancel_and_dispose_failure_never_leak_telemetry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    telemetry = Mock()
    engine = Mock(dispose=AsyncMock(side_effect=OSError("unit disposal failure")))
    monkeypatch.setattr(main, "configure_observability", lambda _: telemetry)
    monkeypatch.setattr(main, "create_database_engine", lambda _: engine)
    monkeypatch.setattr(main, "_run_publisher", AsyncMock(side_effect=asyncio.CancelledError))
    with pytest.raises(OSError, match="unit disposal failure") as raised:
        await main.run_publisher(_settings())
    assert isinstance(raised.value.__context__, asyncio.CancelledError)
    telemetry.shutdown.assert_called_once()
