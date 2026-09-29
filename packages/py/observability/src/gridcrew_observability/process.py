"""Exclusive process signal ownership, not business execution or retry policy."""

from __future__ import annotations

import asyncio
import signal
from collections.abc import Awaitable, Callable
from typing import Any


async def run_until_signal(operation: Callable[[asyncio.Event], Awaitable[None]]) -> None:
    """Ask a service to stop the next batch; let its current batch finish."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    installed: list[tuple[signal.Signals, Any]] = []
    try:
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous = signal.getsignal(signum)
            try:
                loop.add_signal_handler(signum, stop.set)
            except NotImplementedError:
                continue
            installed.append((signum, previous))
        await operation(stop)
    finally:
        for signum, previous in installed:
            loop.remove_signal_handler(signum)
            signal.signal(signum, previous)
