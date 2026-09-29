"""Drain only the owned Workers on a normal process stop signal."""

from __future__ import annotations

from collections.abc import Sequence

from gridcrew_observability.worker_lifecycle import run_owned_workers
from temporalio.worker import Worker


async def run_workers_until_stopped(workers: Sequence[Worker]) -> None:
    # Preserve the archived S5 compatibility probe's public helper contract.
    await run_owned_workers(workers)
