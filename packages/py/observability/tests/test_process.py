"""Signal ownership software tests; not evidence of a real process drain."""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Callable
from unittest.mock import Mock

import pytest
from gridcrew_observability.process import run_until_signal


@pytest.mark.parametrize("fail", [False, True])
async def test_process_signals_request_stop_and_original_handlers_are_restored(
    monkeypatch: pytest.MonkeyPatch,
    fail: bool,
) -> None:
    loop = asyncio.get_running_loop()
    callbacks: dict[signal.Signals, Callable[[], None]] = {}
    prior = {signum: signal.getsignal(signum) for signum in (signal.SIGTERM, signal.SIGINT)}
    removed = Mock()
    restored = Mock()

    def add(signum: signal.Signals, callback: Callable[[], None]) -> None:
        callbacks[signum] = callback

    monkeypatch.setattr(loop, "add_signal_handler", add)
    monkeypatch.setattr(loop, "remove_signal_handler", removed)
    monkeypatch.setattr(signal, "signal", restored)
    error = RuntimeError("unit fatal preserves identity")

    async def operation(stop: asyncio.Event) -> None:
        assert not stop.is_set()
        callbacks[signal.SIGTERM]()
        assert stop.is_set()
        callbacks[signal.SIGINT]()
        if fail:
            raise error

    if fail:
        with pytest.raises(RuntimeError) as raised:
            await run_until_signal(operation)
        assert raised.value is error
    else:
        await run_until_signal(operation)
    assert removed.call_count == restored.call_count == 2
    for signum, previous in prior.items():
        removed.assert_any_call(signum)
        restored.assert_any_call(signum, previous)


async def test_cancellation_remains_cancellation_and_handlers_are_restored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler", Mock())
    removed, restored = Mock(), Mock()
    monkeypatch.setattr(loop, "remove_signal_handler", removed)
    monkeypatch.setattr(signal, "signal", restored)

    async def operation(stop: asyncio.Event) -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await run_until_signal(operation)
    assert removed.call_count == restored.call_count == 2


async def test_unavailable_native_signal_api_keeps_normal_service_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "add_signal_handler", Mock(side_effect=NotImplementedError))
    removed = Mock()
    monkeypatch.setattr(loop, "remove_signal_handler", removed)

    async def operation(stop: asyncio.Event) -> None:
        assert not stop.is_set()
        raise RuntimeError("unit operation failure")

    with pytest.raises(RuntimeError, match="unit operation failure"):
        await run_until_signal(operation)
    removed.assert_not_called()
